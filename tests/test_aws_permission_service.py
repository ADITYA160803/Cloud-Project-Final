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
    PermissionStatus,
    SimulationGroup,
    build_plan_simulation_groups,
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


def _sim_response(denied=None, decision="implicitDeny", omit_actions=None):
    denied_set = set(denied or [])
    omit_set = set(omit_actions or [])
    return {
        "EvaluationResults": [
            {
                "EvalActionName": act,
                "EvalDecision": decision if act in denied_set else "allowed",
            }
            for act, _ in STAGE1_REQUIRED_ACTIONS
            if act not in omit_set
        ]
    }


def _policy_aware_simulator(
    allowed_instance_type: str = "t3.micro",
    allowed_pass_role_service: str = "ec2.amazonaws.com",
    allowed_role_arn_prefix: str = "arn:aws:iam::082229155432:role/cc-stage1-",
    denied_actions=None,
    omit_actions=None,
    omit_resource_arn: str = "",
):
    """Simulates AWS IAM Policy 1 & Policy 2 resource and condition evaluation."""
    denied_set = set(denied_actions or [])
    omit_set = set(omit_actions or [])

    def _simulate(**kwargs):
        actions = kwargs.get("ActionNames", [])
        resources = kwargs.get("ResourceArns", ["*"])
        ctx = {
            c["ContextKeyName"]: c.get("ContextKeyValues", [])
            for c in kwargs.get("ContextEntries", [])
        }
        evals = []
        for act in actions:
            if act in omit_set:
                continue
            for res in resources:
                if omit_resource_arn and res == omit_resource_arn:
                    continue
                dec = "allowed"
                if act in denied_set:
                    dec = "implicitDeny"
                elif act == "iam:PassRole":
                    svc_vals = ctx.get("iam:PassedToService", [])
                    if not res.startswith(allowed_role_arn_prefix) or allowed_pass_role_service not in svc_vals:
                        dec = "implicitDeny"
                elif act == "iam:AttachRolePolicy":
                    pol_vals = ctx.get("iam:PolicyARN", [])
                    if (
                        not res.startswith(allowed_role_arn_prefix)
                        or "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore" not in pol_vals
                    ):
                        dec = "implicitDeny"
                elif act == "ec2:RunInstances":
                    reg_vals = ctx.get("aws:RequestedRegion", [])
                    if "ap-south-1" not in reg_vals:
                        dec = "implicitDeny"
                    elif res.endswith(":instance/*"):
                        if allowed_instance_type not in ctx.get("ec2:InstanceType", []):
                            dec = "implicitDeny"
                elif act == "ec2:CreateTags":
                    reg_vals = ctx.get("aws:RequestedRegion", [])
                    if "ap-south-1" not in reg_vals:
                        dec = "implicitDeny"
                    elif not res.endswith(":security-group/*"):
                        if "RunInstances" not in ctx.get("ec2:CreateAction", []):
                            dec = "implicitDeny"
                evals.append(
                    {
                        "EvalActionName": act,
                        "EvalResourceName": res,
                        "EvalDecision": dec,
                    }
                )
        return {"EvaluationResults": evals, "IsTruncated": False}

    return _simulate


def test_all_permissions_allowed():
    auth = _make_auth()
    iam_mock = MagicMock()
    iam_mock.simulate_principal_policy.side_effect = _policy_aware_simulator()

    with patch.object(auth, "get_boto3_client", return_value=iam_mock):
        report = AWSPermissionService(auth_service=auth).check_stage1_readiness(
            expected_account_id="082229155432",
            expected_region="ap-south-1",
        )

    assert report.ready is True
    assert report.account_match is True
    assert report.region_match is True
    assert report.pass_role_status == PermissionStatus.VERIFIED_ALLOWED
    assert report.cleanup_ready is True
    assert report.denied_actions == []
    assert report.unverified_actions == []
    assert len(report.limitations) >= 1
    by_act = {c.action: c for c in report.checks}
    assert "iam:PassedToService" in by_act["iam:PassRole"].context_keys
    assert "iam:PolicyARN" in by_act["iam:AttachRolePolicy"].context_keys
    assert "ec2:InstanceType" in by_act["ec2:RunInstances"].context_keys
    assert "ec2:CreateAction" in by_act["ec2:CreateTags"].context_keys


def test_explicit_deny_blocks():
    auth = _make_auth()
    iam_mock = MagicMock()
    iam_mock.simulate_principal_policy.return_value = _sim_response(
        denied={"ec2:RunInstances"},
        decision="explicitDeny",
    )

    with patch.object(auth, "get_boto3_client", return_value=iam_mock):
        report = AWSPermissionService(auth_service=auth).check_stage1_readiness("082229155432", "ap-south-1")

    assert report.ready is False
    assert "ec2:RunInstances" in report.denied_actions
    by_act = {c.action: c for c in report.checks}
    assert by_act["ec2:RunInstances"].status == PermissionStatus.VERIFIED_DENIED
    assert "explicitDeny" in by_act["ec2:RunInstances"].detail


def test_implicit_deny_blocks():
    auth = _make_auth()
    iam_mock = MagicMock()
    iam_mock.simulate_principal_policy.return_value = _sim_response(
        denied={"ec2:RunInstances"},
        decision="implicitDeny",
    )

    with patch.object(auth, "get_boto3_client", return_value=iam_mock):
        report = AWSPermissionService(auth_service=auth).check_stage1_readiness("082229155432", "ap-south-1")

    assert report.ready is False
    assert "ec2:RunInstances" in report.denied_actions
    assert any("Denied permissions" in r for r in report.blocking_reasons)


def test_missing_evaluation_results_marks_unverified_and_blocks():
    auth = _make_auth()
    iam_mock = MagicMock()
    iam_mock.simulate_principal_policy.side_effect = _policy_aware_simulator(
        omit_actions={"ec2:CreateTags"}
    )

    with patch.object(auth, "get_boto3_client", return_value=iam_mock):
        report = AWSPermissionService(auth_service=auth).check_stage1_readiness("082229155432", "ap-south-1")

    assert report.ready is False
    assert "ec2:CreateTags" in report.unverified_actions
    by_act = {c.action: c for c in report.checks}
    assert by_act["ec2:CreateTags"].status == PermissionStatus.UNVERIFIED
    assert "Missing simulation evaluation" in by_act["ec2:CreateTags"].detail


def test_incomplete_resource_evaluation_marks_unverified_and_blocks():
    auth = _make_auth()
    iam_mock = MagicMock()
    # Omit one of the dependent resources for ec2:RunInstances
    iam_mock.simulate_principal_policy.side_effect = _policy_aware_simulator(
        omit_resource_arn="arn:aws:ec2:ap-south-1:082229155432:subnet/*"
    )

    with patch.object(auth, "get_boto3_client", return_value=iam_mock):
        report = AWSPermissionService(auth_service=auth).check_stage1_readiness("082229155432", "ap-south-1")

    assert report.ready is False
    assert "ec2:RunInstances" in report.unverified_actions


def test_incorrect_resource_arn_blocks():
    auth = _make_auth()
    iam_mock = MagicMock()
    # Policy only allows a different role prefix, not cc-stage1-*
    iam_mock.simulate_principal_policy.side_effect = _policy_aware_simulator(
        allowed_role_arn_prefix="arn:aws:iam::082229155432:role/other-prefix-"
    )

    with patch.object(auth, "get_boto3_client", return_value=iam_mock):
        report = AWSPermissionService(auth_service=auth).check_stage1_readiness("082229155432", "ap-south-1")

    assert report.ready is False
    assert report.pass_role_status == PermissionStatus.VERIFIED_DENIED
    assert "iam:PassRole" in report.denied_actions
    assert "iam:AttachRolePolicy" in report.denied_actions


def test_lambda_permission_requirements_match_create_only_tagged_and_untagged_paths():
    def build_spec(lambda_tags=None):
        lambda_config = {
            "function_name": "cloudchat-lambda-test-20261129",
            "role_ref": "lambda_role",
        }
        if lambda_tags is not None:
            lambda_config["tags"] = lambda_tags
        return NormalizedInfrastructureSpec(
            service=AWSService.MULTI_SERVICE,
            region="ap-south-1",
            user_request="Create a Lambda function",
            service_specs=[
                ServiceResourceItem(
                    logical_id="lambda_role",
                    service=AWSService.IAM,
                    config={
                        "name": "cloudchat-lambda-execution",
                        "assume_role_service": "lambda.amazonaws.com",
                        "managed_policy_arns": [
                            "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
                        ],
                    },
                ),
                ServiceResourceItem(
                    logical_id="lambda_function",
                    service=AWSService.LAMBDA,
                    config=lambda_config,
                ),
            ],
        )

    _, required, _ = build_plan_simulation_groups(build_spec(), "082229155432", "ap-south-1")
    assert {action for action, _ in required} == {
        "iam:CreateRole",
        "iam:AttachRolePolicy",
        "iam:GetRole",
        "iam:PassRole",
        "lambda:CreateFunction",
        "lambda:GetFunction",
    }

    _, tagged_required, _ = build_plan_simulation_groups(
        build_spec({"Environment": "test"}), "082229155432", "ap-south-1"
    )
    tagged_actions = {action for action, _ in tagged_required}
    assert "lambda:TagResource" in tagged_actions
    assert "lambda:UpdateFunctionCode" not in tagged_actions
    assert "lambda:UpdateFunctionConfiguration" not in tagged_actions


def test_missing_condition_context_marks_unverified():
    auth = _make_auth()
    iam_mock = MagicMock()
    group = SimulationGroup(
        name="missing_ctx_group",
        actions=("iam:PassRole",),
        resource_arns=("arn:aws:iam::082229155432:role/cc-stage1-app-role-00000000",),
        context_entries=(),
        requires_context=True,
    )
    svc = AWSPermissionService(auth_service=auth)
    res = svc._simulate_group(iam_mock, "arn:aws:iam::082229155432:role/CloudChatTerraformDeployRole", group)
    assert res["iam:PassRole"][0] == PermissionStatus.UNVERIFIED
    iam_mock.simulate_principal_policy.assert_not_called()


def test_pass_role_restricted_to_ec2_blocks_other_service():
    auth = _make_auth()
    iam_mock = MagicMock()
    # Policy only allows lambda.amazonaws.com, so EC2 PassRole simulation must be denied
    iam_mock.simulate_principal_policy.side_effect = _policy_aware_simulator(
        allowed_pass_role_service="lambda.amazonaws.com"
    )

    with patch.object(auth, "get_boto3_client", return_value=iam_mock):
        report = AWSPermissionService(auth_service=auth).check_stage1_readiness("082229155432", "ap-south-1")

    assert report.ready is False
    assert report.pass_role_status == PermissionStatus.VERIFIED_DENIED
    assert any("iam:PassRole" in r for r in report.blocking_reasons)


def test_run_instances_restricted_to_t3_micro_blocks_other_instance_type():
    auth = _make_auth()
    iam_mock = MagicMock()
    # Policy allows t3.micro, but readiness check requests t3.large
    iam_mock.simulate_principal_policy.side_effect = _policy_aware_simulator(
        allowed_instance_type="t3.micro"
    )

    with patch.object(auth, "get_boto3_client", return_value=iam_mock):
        report = AWSPermissionService(auth_service=auth).check_stage1_readiness(
            "082229155432",
            "ap-south-1",
            instance_type="t3.large",
        )

    assert report.ready is False
    assert "ec2:RunInstances" in report.denied_actions


def test_missing_cleanup_permission_blocks():
    auth = _make_auth()
    iam_mock = MagicMock()
    iam_mock.simulate_principal_policy.side_effect = _policy_aware_simulator(
        denied_actions={"ec2:DeleteVpc"}
    )

    with patch.object(auth, "get_boto3_client", return_value=iam_mock):
        report = AWSPermissionService(auth_service=auth).check_stage1_readiness("082229155432", "ap-south-1")

    assert report.ready is False
    assert report.cleanup_ready is False
    assert "ec2:DeleteVpc" in report.denied_actions


def test_permission_check_unavailable_marks_unverified_and_blocks():
    auth = _make_auth()
    iam_mock = MagicMock()
    iam_mock.simulate_principal_policy.side_effect = ClientError(
        {"Error": {"Code": "AccessDenied", "Message": "Simulate denied"}},
        "SimulatePrincipalPolicy",
    )
    ec2_mock = MagicMock()
    ec2_mock.create_vpc.side_effect = ClientError({"Error": {"Code": "DryRunOperation", "Message": "DryRun"}}, "CreateVpc")
    ec2_mock.create_internet_gateway.side_effect = ClientError({"Error": {"Code": "DryRunOperation", "Message": "DryRun"}}, "CreateIGW")

    with patch.object(auth, "get_boto3_client", side_effect=lambda svc, **kw: iam_mock if svc == "iam" else ec2_mock):
        report = AWSPermissionService(auth_service=auth).check_stage1_readiness("082229155432", "ap-south-1")

    assert report.ready is False
    assert report.pass_role_status == PermissionStatus.UNVERIFIED
    assert "iam:CreateRole" in report.unverified_actions
    assert "iam:PassRole" in report.unverified_actions
    by_act = {c.action: c.status for c in report.checks}
    assert by_act["ec2:CreateVpc"] == PermissionStatus.VERIFIED_ALLOWED
    assert by_act["iam:CreateRole"] == PermissionStatus.UNVERIFIED


def test_incorrect_aws_account_blocks():
    auth = _make_auth(account_id="082229155432")
    iam_mock = MagicMock()
    iam_mock.simulate_principal_policy.side_effect = _policy_aware_simulator()

    with patch.object(auth, "get_boto3_client", return_value=iam_mock):
        report = AWSPermissionService(auth_service=auth).check_stage1_readiness("999999999999", "ap-south-1")

    assert report.ready is False
    assert report.account_match is False
    assert any("Account mismatch" in r for r in report.blocking_reasons)


def test_incorrect_region_blocks():
    auth = _make_auth(region="ap-south-1")
    iam_mock = MagicMock()
    iam_mock.simulate_principal_policy.side_effect = _policy_aware_simulator()

    with patch.object(auth, "get_boto3_client", return_value=iam_mock):
        report = AWSPermissionService(auth_service=auth).check_stage1_readiness("082229155432", "us-east-1")

    assert report.ready is False
    assert report.region_match is False
    assert any("Region mismatch" in r for r in report.blocking_reasons)


def test_attempted_deployment_while_blocked_raises_and_skips_boto3(tmp_path, monkeypatch):
    db_file = tmp_path / "gate_block.db"
    init_db(db_file)
    repo = DeploymentRepository(db_path=db_file)
    spec = NormalizedInfrastructureSpec(
        region="ap-south-1",
        resources=[NormalizedEC2Spec(name="gate-ec2", region="ap-south-1", ami=AMIResolutionResult(ami_id="ami-123", status="resolved"))],
        user_request="Deploy EC2",
    )
    h = spec_hash(spec)
    dep_id = "dep-gate-block-1"
    repo.create(DeploymentRecord(
        deployment_id=dep_id,
        user_request="Deploy EC2",
        approval_status=ApprovalStatus.APPROVED,
        plan_hash=h,
        normalized_spec=spec.model_dump(mode="json"),
        aws_account_id="082229155432",
        aws_region="ap-south-1",
    ))

    auth = _make_auth()
    iam_mock = MagicMock()
    iam_mock.simulate_principal_policy.side_effect = _policy_aware_simulator(denied_actions={"iam:PassRole"})
    deployer_mock = MagicMock(spec=Boto3Deployer)
    deployer_mock.auth_service = auth

    svc = DeploymentService(
        repository=repo,
        auth_service=auth,
        boto3_deployer=deployer_mock,
        permission_service=AWSPermissionService(auth_service=auth),
    )
    monkeypatch.setattr(AppConfig, "is_real_deployment_allowed", lambda self: True)

    with patch.object(auth, "get_boto3_client", return_value=iam_mock):
        with pytest.raises(ApprovalError, match="Pre-deployment AWS permission gate blocked"):
            svc.execute_deployment(dep_id, spec, h)

    deployer_mock.deploy_ec2.assert_not_called()
    deployer_mock.deploy_stack.assert_not_called()
    assert repo.get(dep_id).status == DeploymentStatus.FAILED


def test_all_nine_multi_arn_actions_verified_when_each_arn_simulated_separately():
    auth = _make_auth()
    iam_mock = MagicMock()
    seen_resource_batches = []

    def _per_arn_sim(**kwargs):
        resources = kwargs.get("ResourceArns", [])
        seen_resource_batches.append(list(resources))
        # Assert every SimulatePrincipalPolicy call passes exactly 1 ResourceArn
        assert len(resources) == 1
        return _policy_aware_simulator()(**kwargs)

    iam_mock.simulate_principal_policy.side_effect = _per_arn_sim

    with patch.object(auth, "get_boto3_client", return_value=iam_mock):
        report = AWSPermissionService(auth_service=auth).check_stage1_readiness("082229155432", "ap-south-1")

    assert report.ready is True
    nine_actions = [
        "ec2:CreateSubnet",
        "ec2:AttachInternetGateway",
        "ec2:CreateRouteTable",
        "ec2:AssociateRouteTable",
        "ec2:CreateSecurityGroup",
        "ec2:CreateTags",
        "iam:AddRoleToInstanceProfile",
        "ec2:RunInstances",
        "ec2:DetachInternetGateway",
    ]
    by_act = {c.action: c.status for c in report.checks}
    for act in nine_actions:
        assert by_act[act] == PermissionStatus.VERIFIED_ALLOWED
    assert all(len(batch) == 1 for batch in seen_resource_batches)


def test_template_or_mismatched_eval_resource_name_stays_unverified():
    auth = _make_auth()
    iam_mock = MagicMock()

    def _template_sim(**kwargs):
        actions = kwargs.get("ActionNames", [])
        resources = kwargs.get("ResourceArns", [])
        # Simulate AWS returning an unexpanded template ARN instead of the queried ResourceArn
        if "ec2:CreateSubnet" in actions:
            return {
                "EvaluationResults": [
                    {
                        "EvalActionName": "ec2:CreateSubnet",
                        "EvalResourceName": "arn:aws:ec2:${Region}:${Account}:${ResourceType}/${ResourcePath}",
                        "EvalDecision": "allowed",
                    }
                ],
                "IsTruncated": False,
            }
        return _policy_aware_simulator()(ActionNames=actions, ResourceArns=resources, ContextEntries=kwargs.get("ContextEntries", []))

    iam_mock.simulate_principal_policy.side_effect = _template_sim

    with patch.object(auth, "get_boto3_client", return_value=iam_mock):
        report = AWSPermissionService(auth_service=auth).check_stage1_readiness("082229155432", "ap-south-1")

    assert report.ready is False
    assert "ec2:CreateSubnet" in report.unverified_actions


def test_pagination_across_marker_collects_all_evaluations():
    auth = _make_auth()
    iam_mock = MagicMock()

    def _paged_sim(**kwargs):
        marker = kwargs.get("Marker")
        actions = kwargs.get("ActionNames", [])
        res = kwargs.get("ResourceArns", ["*"])[0]
        if len(actions) > 1 and marker is None:
            return {
                "EvaluationResults": [
                    {"EvalActionName": actions[0], "EvalResourceName": res, "EvalDecision": "allowed"}
                ],
                "IsTruncated": True,
                "Marker": "page-2",
            }
        if marker == "page-2":
            return {
                "EvaluationResults": [
                    {"EvalActionName": act, "EvalResourceName": res, "EvalDecision": "allowed"}
                    for act in actions[1:]
                ],
                "IsTruncated": False,
            }
        return {
            "EvaluationResults": [
                {"EvalActionName": act, "EvalResourceName": res, "EvalDecision": "allowed"}
                for act in actions
            ],
            "IsTruncated": False,
        }

    iam_mock.simulate_principal_policy.side_effect = _paged_sim

    with patch.object(auth, "get_boto3_client", return_value=iam_mock):
        report = AWSPermissionService(auth_service=auth).check_stage1_readiness("082229155432", "ap-south-1")

    assert report.ready is True
    assert report.unverified_actions == []


def test_truncated_without_marker_marks_unverified():
    auth = _make_auth()
    iam_mock = MagicMock()
    group = SimulationGroup(
        name="truncated_no_marker",
        actions=("ec2:DescribeVpcs",),
        resource_arns=("*",),
    )
    iam_mock.simulate_principal_policy.return_value = {
        "EvaluationResults": [
            {"EvalActionName": "ec2:DescribeVpcs", "EvalResourceName": "*", "EvalDecision": "allowed"}
        ],
        "IsTruncated": True,
    }
    svc = AWSPermissionService(auth_service=auth)
    res = svc._simulate_group(iam_mock, "arn:aws:iam::082229155432:role/CloudChatTerraformDeployRole", group)
    assert res["ec2:DescribeVpcs"][0] == PermissionStatus.UNVERIFIED


def test_add_role_to_instance_profile_evaluated_against_profile_arn_only():
    auth = _make_auth()
    iam_mock = MagicMock()
    add_role_calls = []

    def _capture_sim(**kwargs):
        if "iam:AddRoleToInstanceProfile" in kwargs.get("ActionNames", []):
            add_role_calls.append(list(kwargs.get("ResourceArns", [])))
        return _policy_aware_simulator()(**kwargs)

    iam_mock.simulate_principal_policy.side_effect = _capture_sim

    with patch.object(auth, "get_boto3_client", return_value=iam_mock):
        report = AWSPermissionService(auth_service=auth).check_stage1_readiness("082229155432", "ap-south-1")

    assert report.ready is True
    assert add_role_calls == [
        ["arn:aws:iam::082229155432:instance-profile/cc-stage1-app-profile-00000000"]
    ]
    by_act = {c.action: c for c in report.checks}
    assert by_act["iam:AddRoleToInstanceProfile"].status == PermissionStatus.VERIFIED_ALLOWED
    assert by_act["iam:AddRoleToInstanceProfile"].resource_arns == [
        "arn:aws:iam::082229155432:instance-profile/cc-stage1-app-profile-00000000"
    ]
    # iam:PassRole remains independently checked against the role ARN with iam:PassedToService
    assert by_act["iam:PassRole"].status == PermissionStatus.VERIFIED_ALLOWED
    assert by_act["iam:PassRole"].resource_arns == [
        "arn:aws:iam::082229155432:role/cc-stage1-app-role-00000000"
    ]
    assert "iam:PassedToService" in by_act["iam:PassRole"].context_keys


def test_add_role_to_instance_profile_implicit_deny_returns_verified_denied():
    auth = _make_auth()
    iam_mock = MagicMock()
    iam_mock.simulate_principal_policy.side_effect = _policy_aware_simulator(
        denied_actions={"iam:AddRoleToInstanceProfile"}
    )

    with patch.object(auth, "get_boto3_client", return_value=iam_mock):
        report = AWSPermissionService(auth_service=auth).check_stage1_readiness("082229155432", "ap-south-1")

    assert report.ready is False
    assert "iam:AddRoleToInstanceProfile" in report.denied_actions
    by_act = {c.action: c.status for c in report.checks}
    assert by_act["iam:AddRoleToInstanceProfile"] == PermissionStatus.VERIFIED_DENIED


def test_add_role_to_instance_profile_missing_evaluation_remains_unverified():
    auth = _make_auth()
    iam_mock = MagicMock()
    iam_mock.simulate_principal_policy.side_effect = _policy_aware_simulator(
        omit_actions={"iam:AddRoleToInstanceProfile"}
    )

    with patch.object(auth, "get_boto3_client", return_value=iam_mock):
        report = AWSPermissionService(auth_service=auth).check_stage1_readiness("082229155432", "ap-south-1")

    assert report.ready is False
    assert "iam:AddRoleToInstanceProfile" in report.unverified_actions
    by_act = {c.action: c.status for c in report.checks}
    assert by_act["iam:AddRoleToInstanceProfile"] == PermissionStatus.UNVERIFIED
