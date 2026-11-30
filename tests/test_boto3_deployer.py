from unittest.mock import MagicMock

from botocore.exceptions import ClientError

from core.models import (
    AMIResolutionResult,
    DeploymentMode,
    NetworkSpec,
    NormalizedEC2Spec,
    NormalizedInfrastructureSpec,
    StorageSpec,
    TerraformExecutionStage,
    VolumeType,
)
from services.aws_auth_service import AWSAuthService
from services.boto3_deployer import Boto3Deployer, build_plan, spec_hash


def _make_spec(
    *,
    region: str = "ap-south-1",
    deployment_mode: DeploymentMode = DeploymentMode.PRIVATE,
    public_ip: bool = False,
    vpc_id: str = "vpc-11112222",
    subnet_id: str = "subnet-33334444",
    security_group_ids=None,
    allowed_ssh_cidrs=None,
    ami_id: str = "ami-00bb6a80f01f03502",
) -> NormalizedInfrastructureSpec:
    ec2 = NormalizedEC2Spec(
        name="web-app",
        instance_type="t3.micro",
        region=region,
        ami=AMIResolutionResult(ami_id=ami_id, status="resolved"),
        storage=StorageSpec(size_gb=20, volume_type=VolumeType.GP3, encrypted=True),
        network=NetworkSpec(
            deployment_mode=deployment_mode,
            public_ip=public_ip,
            vpc_id=vpc_id,
            subnet_id=subnet_id,
            security_group_ids=security_group_ids or [],
            allowed_ssh_cidrs=allowed_ssh_cidrs or [],
        ),
        tags={"Team": "Platform"},
    )
    return NormalizedInfrastructureSpec(
        region=region,
        resources=[ec2],
        user_request="Create a private EC2 instance in Mumbai",
    )


def test_spec_hash_is_canonical_and_stable():
    spec_a = _make_spec()
    spec_b = NormalizedInfrastructureSpec.model_validate(spec_a.model_dump(mode="json"))

    h1 = spec_hash(spec_a)
    h2 = spec_hash(spec_b)
    assert len(h1) == 64
    assert h1 == h2

    spec_c = _make_spec(region="us-east-1")
    assert spec_hash(spec_c) != h1


def test_build_plan_without_existing_sg():
    spec = _make_spec()
    plan = build_plan("dep-12345678", spec)

    assert plan.plan_passed is True
    assert plan.stage == TerraformExecutionStage.COMPLETED
    # Must NOT falsely mark Terraform CLI stages as passed
    assert plan.format_passed is False
    assert plan.init_passed is False
    assert plan.validation_passed is False

    assert plan.plan_hash == spec_hash(spec)
    assert plan.to_add == 5
    assert plan.to_change == 0
    assert plan.to_destroy == 0
    types = [a["type"] for a in plan.actions]
    assert "aws_security_group" in types
    assert "aws_instance" in types


def test_build_plan_reuses_existing_sg_and_validates_errors():
    spec_with_sg = _make_spec(security_group_ids=["sg-existing123"])
    plan = build_plan("dep-12345678", spec_with_sg)

    assert plan.plan_passed is True
    assert plan.to_add == 4
    types = [a["type"] for a in plan.actions]
    assert "aws_security_group" not in types

    bad_ssh_spec = _make_spec(allowed_ssh_cidrs=["0.0.0.0/0"])
    bad_plan = build_plan("dep-bad", bad_ssh_spec)
    assert bad_plan.plan_passed is False
    assert bad_plan.stage == TerraformExecutionStage.FAILED
    assert "0.0.0.0/0" in (bad_plan.error_message or "")


def test_deploy_ec2_creates_resources_and_enforces_hardening():
    iam_mock = MagicMock()
    ec2_mock = MagicMock()
    ec2_mock.create_security_group.return_value = {"GroupId": "sg-new999"}
    ec2_mock.run_instances.return_value = {
        "Instances": [
            {
                "InstanceId": "i-new12345",
                "PrivateIpAddress": "10.0.1.25",
            }
        ]
    }

    auth = AWSAuthService()
    deployer = Boto3Deployer(
        auth_service=auth,
        iam_client=iam_mock,
        ec2_client=ec2_mock,
        iam_retry_attempts=2,
        iam_retry_delay_seconds=0.0,
    )

    events = []
    spec = _make_spec(allowed_ssh_cidrs=["203.0.113.10/32"])
    result = deployer.deploy_ec2(
        spec=spec,
        deployment_id="dep-abcd1234",
        progress_callback=lambda step, msg: events.append((step, msg)),
    )

    assert result["status"] == "SUCCEEDED"
    assert result["instance_id"] == "i-new12345"
    assert result["security_group_id"] == "sg-new999"
    assert result["private_ip"] == "10.0.1.25"
    assert result["public_ip"] is None
    assert "i-new12345" in result["resource_ids"]
    assert "sg-new999" in result["resource_ids"]
    assert len(events) > 0

    # IAM assertions
    iam_mock.create_role.assert_called_once()
    iam_mock.attach_role_policy.assert_called_once_with(
        RoleName=result["iam_role_name"],
        PolicyArn="arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore",
    )
    iam_mock.create_instance_profile.assert_called_once()
    iam_mock.add_role_to_instance_profile.assert_called_once()

    # Security group egress: TCP 443 and TCP 80
    egress_call = ec2_mock.authorize_security_group_egress.call_args.kwargs
    ports = {(p["FromPort"], p["ToPort"], p["IpProtocol"]) for p in egress_call["IpPermissions"]}
    assert ports == {(443, 443, "tcp"), (80, 80, "tcp")}

    # Restricted SSH ingress
    ingress_call = ec2_mock.authorize_security_group_ingress.call_args.kwargs
    assert ingress_call["IpPermissions"][0]["IpRanges"][0]["CidrIp"] == "203.0.113.10/32"

    # EC2 hardening assertions
    run_kwargs = ec2_mock.run_instances.call_args.kwargs
    assert run_kwargs["EbsOptimized"] is True
    assert run_kwargs["Monitoring"] == {"Enabled": True}
    assert run_kwargs["MetadataOptions"]["HttpTokens"] == "required"
    assert run_kwargs["BlockDeviceMappings"][0]["Ebs"]["Encrypted"] is True
    assert run_kwargs["NetworkInterfaces"][0]["AssociatePublicIpAddress"] is False


def test_deploy_ec2_reuses_existing_security_group_and_retries_iam_propagation():
    iam_mock = MagicMock()
    ec2_mock = MagicMock()

    iam_prop_error = ClientError(
        {
            "Error": {
                "Code": "InvalidParameterValue",
                "Message": "Value (web-app-profile-depabcd1) for parameter iamInstanceProfile.name is invalid. Invalid IAM Instance Profile name",
            }
        },
        "RunInstances",
    )
    ec2_mock.run_instances.side_effect = [
        iam_prop_error,
        {"Instances": [{"InstanceId": "i-reusedsg1", "PrivateIpAddress": "10.0.2.10", "PublicIpAddress": "3.10.20.30"}]},
    ]

    deployer = Boto3Deployer(
        auth_service=AWSAuthService(),
        iam_client=iam_mock,
        ec2_client=ec2_mock,
        iam_retry_attempts=3,
        iam_retry_delay_seconds=0.0,
    )

    spec = _make_spec(
        deployment_mode=DeploymentMode.PUBLIC,
        public_ip=True,
        security_group_ids=["sg-existing999"],
    )
    result = deployer.deploy_ec2(spec=spec, deployment_id="dep-abcd1234")

    assert result["status"] == "SUCCEEDED"
    assert result["security_group_id"] == "sg-existing999"
    assert result["instance_id"] == "i-reusedsg1"
    ec2_mock.create_security_group.assert_not_called()
    assert ec2_mock.run_instances.call_count == 2
    assert ec2_mock.run_instances.call_args.kwargs["NetworkInterfaces"][0]["Groups"] == ["sg-existing999"]


def test_deploy_ec2_partial_failure_preserves_created_ids_without_deleting():
    iam_mock = MagicMock()
    ec2_mock = MagicMock()
    ec2_mock.create_security_group.return_value = {"GroupId": "sg-partial123"}
    ec2_mock.run_instances.side_effect = ClientError(
        {"Error": {"Code": "InsufficientInstanceCapacity", "Message": "Capacity unavailable"}},
        "RunInstances",
    )

    deployer = Boto3Deployer(
        auth_service=AWSAuthService(),
        iam_client=iam_mock,
        ec2_client=ec2_mock,
        iam_retry_attempts=1,
        iam_retry_delay_seconds=0.0,
    )

    result = deployer.deploy_ec2(spec=_make_spec(), deployment_id="dep-part5678")

    assert result["status"] == "PARTIALLY_DEPLOYED"
    assert "Capacity unavailable" in (result["error"] or "")
    # IAM role, instance profile, and SG IDs must all be preserved
    assert len(result["resource_ids"]) == 3
    assert "sg-partial123" in result["resource_ids"]
    assert result["partial_resource_ids"] == result["resource_ids"]
    assert len(result["state_resources"]) == 3

    # Must NEVER silently delete created resources
    iam_mock.delete_role.assert_not_called()
    iam_mock.delete_instance_profile.assert_not_called()
    ec2_mock.delete_security_group.assert_not_called()


def test_deploy_ec2_uses_ami_root_device_name_for_al2023_and_ubuntu():
    for root_dev, ami_id in [("/dev/xvda", "ami-al2023"), ("/dev/sda1", "ami-ubuntu22")]:
        iam_mock = MagicMock()
        ec2_mock = MagicMock()
        ec2_mock.create_security_group.return_value = {"GroupId": "sg-dev1"}
        ec2_mock.describe_images.return_value = {"Images": [{"ImageId": ami_id, "RootDeviceName": root_dev}]}
        ec2_mock.run_instances.return_value = {"Instances": [{"InstanceId": "i-dev1", "State": {"Name": "pending"}}]}
        ec2_mock.describe_instances.return_value = {
            "Reservations": [{"Instances": [{"InstanceId": "i-dev1", "State": {"Name": "running"}, "RootDeviceName": root_dev, "PrivateIpAddress": "10.0.1.10", "BlockDeviceMappings": [{"DeviceName": root_dev, "Ebs": {"VolumeId": "vol-root1"}}]}]}]
        }

        deployer = Boto3Deployer(
            auth_service=AWSAuthService(),
            iam_client=iam_mock,
            ec2_client=ec2_mock,
            iam_retry_delay_seconds=0.0,
            instance_wait_delay_seconds=0,
            instance_wait_max_attempts=1,
        )
        res = deployer.deploy_ec2(spec=_make_spec(ami_id=ami_id), deployment_id="dep-dev-test")
        assert res["status"] == "SUCCEEDED"
        ec2_mock.describe_images.assert_called_with(ImageIds=[ami_id])
        assert ec2_mock.run_instances.call_args.kwargs["BlockDeviceMappings"][0]["DeviceName"] == root_dev


def test_deploy_ec2_waiter_refreshes_ips_state_and_root_volume():
    iam_mock = MagicMock()
    ec2_mock = MagicMock()
    ec2_mock.create_security_group.return_value = {"GroupId": "sg-wait1"}
    ec2_mock.describe_images.return_value = {"Images": [{"ImageId": "ami-pub", "RootDeviceName": "/dev/sda1"}]}
    # run_instances returns pending with no public IP yet
    ec2_mock.run_instances.return_value = {
        "Instances": [{"InstanceId": "i-wait1", "State": {"Name": "pending"}, "PrivateIpAddress": "10.0.1.50"}]
    }
    waiter_mock = MagicMock()
    ec2_mock.get_waiter.return_value = waiter_mock
    # describe_instances after waiter returns running + public IP + root volume ID
    ec2_mock.describe_instances.return_value = {
        "Reservations": [{
            "Instances": [{
                "InstanceId": "i-wait1",
                "State": {"Name": "running"},
                "PrivateIpAddress": "10.0.1.50",
                "PublicIpAddress": "13.200.10.20",
                "RootDeviceName": "/dev/sda1",
                "BlockDeviceMappings": [{"DeviceName": "/dev/sda1", "Ebs": {"VolumeId": "vol-0abc123"}}],
            }]
        }]
    }

    deployer = Boto3Deployer(
        auth_service=AWSAuthService(),
        iam_client=iam_mock,
        ec2_client=ec2_mock,
        iam_retry_delay_seconds=0.0,
        instance_wait_delay_seconds=1,
        instance_wait_max_attempts=5,
    )
    spec = _make_spec(ami_id="ami-pub", deployment_mode=DeploymentMode.PUBLIC, public_ip=True)
    res = deployer.deploy_ec2(spec=spec, deployment_id="dep-wait1")

    assert res["status"] == "SUCCEEDED"
    assert res["instance_state"] == "running"
    assert res["private_ip"] == "10.0.1.50"
    assert res["public_ip"] == "13.200.10.20"
    assert res["root_volume_id"] == "vol-0abc123"
    ec2_mock.get_waiter.assert_called_once_with("instance_running")
    waiter_mock.wait.assert_called_once_with(
        InstanceIds=["i-wait1"],
        WaiterConfig={"Delay": 1, "MaxAttempts": 5},
    )


def test_deploy_ec2_waiter_timeout_preserves_instance_and_partial_ids():
    from botocore.exceptions import WaiterError

    iam_mock = MagicMock()
    ec2_mock = MagicMock()
    ec2_mock.create_security_group.return_value = {"GroupId": "sg-timeout1"}
    ec2_mock.describe_images.return_value = {"Images": [{"ImageId": "ami-1", "RootDeviceName": "/dev/xvda"}]}
    ec2_mock.run_instances.return_value = {
        "Instances": [{"InstanceId": "i-timeout1", "State": {"Name": "pending"}}]
    }
    waiter_mock = MagicMock()
    waiter_mock.wait.side_effect = WaiterError("InstanceRunning", "Max attempts exceeded", {})
    ec2_mock.get_waiter.return_value = waiter_mock

    deployer = Boto3Deployer(
        auth_service=AWSAuthService(),
        iam_client=iam_mock,
        ec2_client=ec2_mock,
        iam_retry_delay_seconds=0.0,
        instance_wait_delay_seconds=1,
        instance_wait_max_attempts=2,
    )
    res = deployer.deploy_ec2(spec=_make_spec(ami_id="ami-1"), deployment_id="dep-to1")

    assert res["status"] == "PARTIALLY_DEPLOYED"
    assert "i-timeout1" in res["resource_ids"]
    assert "sg-timeout1" in res["resource_ids"]
    assert res["partial_resource_ids"] == res["resource_ids"]
    ec2_mock.terminate_instances.assert_not_called()
    ec2_mock.delete_security_group.assert_not_called()


def test_ui_credential_rehydration_in_plan_review_and_progress(monkeypatch):
    from unittest.mock import patch
    from core.models import AWSAuthMethod, AWSIdentity, PlannerReadinessStatus, PlannerResult
    from services.aws_auth_service import AWSCredentialsContainer, aws_auth_service
    from ui.plan_review_view import render_plan_review_view
    from ui.deployment_progress_view import render_deployment_progress_view

    orig_creds = aws_auth_service.get_active_credentials()
    orig_ident = aws_auth_service.get_active_identity()
    try:
        creds = AWSCredentialsContainer(profile_name="cloud-chat-deploy", region="ap-south-1")
        ident = AWSIdentity(
            account_id="082229155432",
            arn="arn:aws:sts::082229155432:assumed-role/Role/sess",
            user_id="U123",
            region="ap-south-1",
            auth_method=AWSAuthMethod.PROFILE,
            profile_name="cloud-chat-deploy",
            is_valid=True,
        )

        # 1. Rehydrate when singleton is empty (Plan Review must NOT classify as mock plan)
        aws_auth_service.clear()
        spec = _make_spec()
        session = {
            "aws_credentials": creds,
            "aws_identity": ident,
            "active_plan_result": PlannerResult(readiness=PlannerReadinessStatus.READY, normalized_spec=spec),
            "active_deployment_id": "dep-rehydrate-1",
        }
        with patch("streamlit.session_state", session), \
             patch("streamlit.markdown"), patch("streamlit.subheader"), patch("streamlit.write"), \
             patch("streamlit.info"), patch("streamlit.warning"), patch("streamlit.success"), \
             patch("streamlit.metric"), patch("streamlit.button", return_value=False), \
             patch("streamlit.columns", side_effect=lambda s, **kw: [MagicMock() for _ in range(s if isinstance(s, int) else len(s))]), \
             patch("streamlit.expander", return_value=MagicMock(__enter__=lambda s: s, __exit__=lambda *a: None)):
            render_plan_review_view()
        assert aws_auth_service.get_active_credentials() is creds
        assert session["active_tf_plan_result"].is_mock_plan is False

        # 2. Do NOT overwrite existing valid active credentials
        other_creds = AWSCredentialsContainer(profile_name="other-prof", region="us-east-1")
        other_ident = AWSIdentity(account_id="999999999999", arn="arn:aws:iam::999999999999:user/x", user_id="U999", region="us-east-1", is_valid=True)
        aws_auth_service.set_active_credentials(other_creds, other_ident)
        prog_session = {
            "aws_credentials": creds,
            "aws_identity": ident,
            "active_plan_result": PlannerResult(readiness=PlannerReadinessStatus.READY, normalized_spec=spec),
            "active_plan_hash": spec_hash(spec),
            "active_deployment_id": "dep-rehydrate-2",
            "deployment_executed": True,
            "active_deployment_result": {"status": "COMPLETED (MOCK)", "logs": ""},
        }
        with patch("streamlit.session_state", prog_session), \
             patch("streamlit.markdown"), patch("streamlit.subheader"), patch("streamlit.info"), \
             patch("streamlit.warning"), patch("streamlit.button", return_value=False), \
             patch("streamlit.empty", return_value=MagicMock()), \
             patch("streamlit.columns", side_effect=lambda s, **kw: [MagicMock() for _ in range(s if isinstance(s, int) else len(s))]):
            render_deployment_progress_view()
        assert aws_auth_service.get_active_credentials() is other_creds

        # 3. Rehydrate in Deployment Progress when singleton is empty
        aws_auth_service.clear()
        with patch("streamlit.session_state", prog_session), \
             patch("streamlit.markdown"), patch("streamlit.subheader"), patch("streamlit.info"), \
             patch("streamlit.warning"), patch("streamlit.button", return_value=False), \
             patch("streamlit.empty", return_value=MagicMock()), \
             patch("streamlit.columns", side_effect=lambda s, **kw: [MagicMock() for _ in range(s if isinstance(s, int) else len(s))]):
            render_deployment_progress_view()
        assert aws_auth_service.get_active_credentials() is creds
    finally:
        if orig_creds and orig_ident:
            aws_auth_service.set_active_credentials(orig_creds, orig_ident)
        else:
            aws_auth_service.clear()
