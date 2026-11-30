from unittest.mock import MagicMock, patch
import inspect
import pytest

from core.models import (
    AMIResolutionResult,
    AWSAuthMethod,
    AWSIdentity,
    AWSService,
    DeploymentMode,
    EC2ResourceSpec,
    InterpretedInfrastructure,
    NetworkSpec,
    NormalizedEC2Spec,
    NormalizedInfrastructureSpec,
    PlannerReadinessStatus,
    ServiceResourceItem,
    StorageSpec,
    VerificationStatus,
)
from services.ai_parser import AIInfrastructureParser, has_explicit_no_public_ip
from services.ami_resolver import AMIResolver
from services.aws_auth_service import AWSAuthService, AWSCredentialsContainer
from services.aws_verification_service import AWSVerificationService
from services.boto3_deployer import Boto3Deployer
from services.boto3_service_handlers import deploy_security_group_item
from services.deployment_service import DeploymentService
from services.infrastructure_planner import InfrastructurePlanner


def _make_auth_service() -> AWSAuthService:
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


# ---------------------------------------------------------------------------
# Bug 1: Security Group VPC Binding & No Default VPC Fallback
# ---------------------------------------------------------------------------

def test_existing_vpc_id_propagates_to_security_group_in_planner_and_boto3():
    """Selected VPC ID must propagate into SG config and Boto3 create_security_group."""
    AMIResolver.clear_cache()
    mock_ami_client = MagicMock()
    mock_ami_client.describe_images.return_value = {
        "Images": [
            {
                "ImageId": "ami-0ubuntuap12345678",
                "Name": "ubuntu/images/hvm-ssd/ubuntu-jammy-22.04-amd64-server-20261101",
                "Architecture": "x86_64",
                "OwnerId": "099720109477",
                "CreationDate": "2026-11-01T00:00:00.000Z",
            }
        ]
    }
    mock_dep_resolver = MagicMock()
    mock_dep_resolver.resolve_dependencies.return_value = []

    planner = InfrastructurePlanner(
        ami_resolver=AMIResolver(ec2_client=mock_ami_client),
        dependency_resolver=mock_dep_resolver,
    )

    interpreted = InterpretedInfrastructure(
        service=AWSService.EC2,
        region="ap-south-1",
        user_request="Deploy one Ubuntu Linux EC2 instance in my existing VPC. Do not assign a public IP.",
        resources=[
            EC2ResourceSpec(
                name="app-server",
                instance_type="t3.micro",
                os_preference="Ubuntu 22.04",
                network=NetworkSpec(
                    deployment_mode=DeploymentMode.PUBLIC,
                    public_ip=False,
                    vpc_id="vpc-0d7185276e8dfb35c",
                    subnet_id="subnet-029d51cfb5f292245",
                    security_group_ids=["sg1"],
                    use_existing_vpc=True,
                    use_existing_subnet=True,
                ),
            )
        ],
        service_specs=[
            ServiceResourceItem(
                logical_id="sg1",
                service=AWSService.SECURITY_GROUP,
                config={"name": "sg-testing", "vpc_id": None, "vpc_ref": None},
            ),
            ServiceResourceItem(
                logical_id="iam1",
                service=AWSService.IAM,
                config={"name": "ec2-ssm-role", "create_instance_profile": True},
            ),
        ],
    )

    plan_res = planner.plan(interpreted)
    assert plan_res.readiness == PlannerReadinessStatus.READY
    sg_spec = next(s for s in plan_res.normalized_spec.service_specs if s.logical_id == "sg1")
    assert sg_spec.config["vpc_id"] == "vpc-0d7185276e8dfb35c"

    # Verify Boto3 deploy_security_group_item passes VpcId
    mock_ec2 = MagicMock()
    mock_ec2.create_security_group.return_value = {"GroupId": "sg-0123456789abcdef0"}
    ref_map = {}
    deploy_security_group_item(mock_ec2, sg_spec, ref_map, lambda *a: None, lambda *a: None)
    mock_ec2.create_security_group.assert_called_once()
    assert mock_ec2.create_security_group.call_args.kwargs["VpcId"] == "vpc-0d7185276e8dfb35c"
    assert ref_map["sg1"] == "sg-0123456789abcdef0"


def test_no_default_vpc_fallback_in_planner_and_boto3():
    """Security Group without vpc_id or vpc_ref must fail validation and never fall back to default VPC."""
    planner = InfrastructurePlanner()
    interpreted = InterpretedInfrastructure(
        service=AWSService.SECURITY_GROUP,
        region="ap-south-1",
        user_request="Create a security group",
        service_specs=[
            ServiceResourceItem(
                logical_id="sg1",
                service=AWSService.SECURITY_GROUP,
                config={"name": "sg-no-vpc", "vpc_id": None, "vpc_ref": None},
            )
        ],
    )
    res = planner.plan(interpreted)
    assert res.readiness == PlannerReadinessStatus.VALIDATION_FAILED
    assert any("vpc_id" in e for e in res.validation_errors)

    mock_ec2 = MagicMock()
    with pytest.raises(ValueError, match="default VPC"):
        deploy_security_group_item(
            mock_ec2,
            interpreted.service_specs[0],
            {},
            lambda *a: None,
            lambda *a: None,
        )
    mock_ec2.create_security_group.assert_not_called()

    # Also verify deploy_ec2 rejects SG creation without vpc_id
    auth = _make_auth_service()
    mock_iam = MagicMock()
    mock_iam.create_role.return_value = {"Role": {"Arn": "arn:aws:iam::082229155432:role/r"}}
    deployer = Boto3Deployer(auth_service=auth, iam_client=mock_iam, ec2_client=mock_ec2)
    ec2_spec = NormalizedInfrastructureSpec(
        service=AWSService.EC2,
        region="ap-south-1",
        resources=[
            NormalizedEC2Spec(
                name="app-server",
                instance_type="t3.micro",
                region="ap-south-1",
                ami=AMIResolutionResult(ami_id="ami-0123456789abcdef0"),
                network=NetworkSpec(deployment_mode=DeploymentMode.PUBLIC, public_ip=False, vpc_id=None, subnet_id="subnet-123"),
            )
        ],
    )
    out = deployer.deploy_ec2(ec2_spec, "dep-no-vpc")
    assert out["status"] in ("FAILED", "PARTIALLY_DEPLOYED")
    assert "default VPC" in (out.get("error") or "")
    mock_ec2.create_security_group.assert_not_called()


# ---------------------------------------------------------------------------
# Bug 2: Public IP False Preservation
# ---------------------------------------------------------------------------

def test_public_ip_false_preserved_from_user_intent_to_boto3():
    """'Do not assign a public IP' must yield public_ip=False even in a PUBLIC subnet."""
    prompt = "Deploy one Ubuntu Linux EC2 instance in my existing VPC. Use an existing public subnet. Do not assign a public IP."
    assert has_explicit_no_public_ip(prompt) is True

    parser = AIInfrastructureParser()
    model = InterpretedInfrastructure(
        service=AWSService.EC2,
        region="ap-south-1",
        user_request=prompt,
        resources=[
            EC2ResourceSpec(
                name="app-server",
                instance_type="t3.micro",
                network=NetworkSpec(
                    deployment_mode=DeploymentMode.PUBLIC,
                    public_ip=True,  # Simulate LLM wrongly setting True
                    vpc_id="vpc-0d7185276e8dfb35c",
                    subnet_id="subnet-029d51cfb5f292245",
                ),
            )
        ],
    )
    parser._enforce_network_and_tag_rules(model, prompt)
    assert model.resources[0].network.deployment_mode == DeploymentMode.PUBLIC
    assert model.resources[0].network.public_ip is False

    # Verify Boto3 RunInstances receives AssociatePublicIpAddress=False
    auth = _make_auth_service()
    mock_iam = MagicMock()
    mock_iam.create_role.return_value = {"Role": {"Arn": "arn:aws:iam::082229155432:role/r"}}
    mock_ec2 = MagicMock()
    mock_ec2.create_security_group.return_value = {"GroupId": "sg-111"}
    mock_ec2.describe_images.return_value = {"Images": [{"RootDeviceName": "/dev/sda1"}]}
    mock_ec2.run_instances.return_value = {"Instances": [{"InstanceId": "i-abc123", "State": {"Name": "running"}}]}
    mock_ec2.describe_instances.return_value = {
        "Reservations": [{"Instances": [{"InstanceId": "i-abc123", "State": {"Name": "running"}, "BlockDeviceMappings": []}]}]
    }

    deployer = Boto3Deployer(
        auth_service=auth,
        iam_client=mock_iam,
        ec2_client=mock_ec2,
        iam_retry_attempts=1,
        iam_retry_delay_seconds=0,
        instance_wait_max_attempts=1,
        instance_wait_delay_seconds=0,
    )
    norm_spec = NormalizedInfrastructureSpec(
        service=AWSService.EC2,
        region="ap-south-1",
        user_request=prompt,
        resources=[
            NormalizedEC2Spec(
                name="app-server",
                instance_type="t3.micro",
                region="ap-south-1",
                ami=AMIResolutionResult(ami_id="ami-0ubuntu123", os_preference="Ubuntu 22.04"),
                network=model.resources[0].network,
            )
        ],
    )
    res = deployer.deploy_ec2(norm_spec, "dep-pubip-false")
    assert res["status"] == "SUCCEEDED"
    run_kwargs = mock_ec2.run_instances.call_args.kwargs
    assert run_kwargs["NetworkInterfaces"][0]["AssociatePublicIpAddress"] is False


def test_public_ip_conflict_detected_by_planner():
    """If user forbids public IP but public_ip=True is passed to planner, planner fails validation."""
    planner = InfrastructurePlanner()
    interpreted = InterpretedInfrastructure(
        service=AWSService.EC2,
        region="ap-south-1",
        user_request="Use an existing public subnet. Do not assign a public IP.",
        resources=[
            EC2ResourceSpec(
                name="app-server",
                instance_type="t3.micro",
                network=NetworkSpec(
                    deployment_mode=DeploymentMode.PUBLIC,
                    public_ip=True,
                    vpc_id="vpc-0d7185276e8dfb35c",
                    subnet_id="subnet-029d51cfb5f292245",
                ),
            )
        ],
    )
    res = planner.plan(interpreted)
    assert res.readiness == PlannerReadinessStatus.VALIDATION_FAILED
    assert any("public IP" in e for e in res.validation_errors)


# ---------------------------------------------------------------------------
# Bug 3: Ubuntu AMI Selection & No Silent AL2023 Substitution
# ---------------------------------------------------------------------------

def test_ubuntu_ami_selection_validates_canonical_owner_and_arch():
    """AMIResolver resolves official Canonical Ubuntu AMI in ap-south-1 and never substitutes AL2023."""
    AMIResolver.clear_cache()
    mock_ec2 = MagicMock()
    mock_ec2.describe_images.return_value = {
        "Images": [
            {
                "ImageId": "ami-untrusted999",
                "Name": "ubuntu/images/hvm-ssd/ubuntu-jammy-22.04-amd64-server-20261120",
                "Architecture": "x86_64",
                "OwnerId": "111122223333",  # Wrong owner must be rejected
                "CreationDate": "2026-11-20T00:00:00.000Z",
            },
            {
                "ImageId": "ami-0canonicalubuntu22",
                "Name": "ubuntu/images/hvm-ssd/ubuntu-jammy-22.04-amd64-server-20261101",
                "Architecture": "x86_64",
                "OwnerId": "099720109477",  # Canonical
                "CreationDate": "2026-11-01T00:00:00.000Z",
            },
        ]
    }
    resolver = AMIResolver(ec2_client=mock_ec2)
    res = resolver.resolve(region="ap-south-1", instance_type="t3.micro", os_preference="Ubuntu 22.04")
    assert res.status == "resolved"
    assert res.ami_id == "ami-0canonicalubuntu22"
    assert res.owner == "099720109477"
    assert res.architecture == "x86_64"
    assert "Ubuntu" in res.os_preference
    assert mock_ec2.describe_images.call_args.kwargs["Owners"] == ["099720109477"]


def test_ubuntu_ami_failure_never_falls_back_to_amazon_linux():
    """If Ubuntu AMI cannot be resolved, AMIResolver returns lookup_failed instead of AL2023."""
    AMIResolver.clear_cache()
    mock_ec2 = MagicMock()
    mock_ec2.describe_images.return_value = {"Images": []}
    resolver = AMIResolver(ec2_client=mock_ec2)
    res = resolver.resolve(region="ap-south-1", instance_type="t3.micro", os_preference="Ubuntu 22.04")
    assert res.status == "lookup_failed"
    assert res.ami_id is None
    assert "Amazon Linux" not in (res.image_name or "")


# ---------------------------------------------------------------------------
# Bug 4: IMDSv2 & Detailed Monitoring Propagation + Verification
# ---------------------------------------------------------------------------

def test_imdsv2_and_detailed_monitoring_propagate_and_verify():
    """IMDSv2 (HttpTokens=required) and Detailed Monitoring propagate to RunInstances and Verification."""
    auth = _make_auth_service()
    mock_iam = MagicMock()
    mock_iam.create_role.return_value = {"Role": {"Arn": "arn:aws:iam::082229155432:role/r"}}
    mock_ec2 = MagicMock()
    mock_ec2.create_security_group.return_value = {"GroupId": "sg-222"}
    mock_ec2.describe_images.return_value = {"Images": [{"RootDeviceName": "/dev/sda1"}]}
    mock_ec2.run_instances.return_value = {"Instances": [{"InstanceId": "i-imdsv2mon", "State": {"Name": "running"}}]}
    mock_ec2.describe_instances.return_value = {
        "Reservations": [
            {
                "Instances": [
                    {
                        "InstanceId": "i-imdsv2mon",
                        "InstanceType": "t3.micro",
                        "ImageId": "ami-0ubuntu22",
                        "State": {"Name": "running"},
                        "VpcId": "vpc-0d7185276e8dfb35c",
                        "SubnetId": "subnet-029d51cfb5f292245",
                        "PublicIpAddress": None,
                        "PrivateIpAddress": "10.90.2.10",
                        "RootDeviceName": "/dev/sda1",
                        "MetadataOptions": {"HttpTokens": "required", "HttpEndpoint": "enabled"},
                        "Monitoring": {"State": "enabled"},
                        "BlockDeviceMappings": [{"DeviceName": "/dev/sda1", "Ebs": {"VolumeId": "vol-123"}}],
                    }
                ]
            }
        ]
    }
    mock_ec2.describe_volumes.return_value = {
        "Volumes": [
            {
                "VolumeId": "vol-123",
                "Size": 8,
                "VolumeType": "gp3",
                "Encrypted": True,
                "Attachments": [{"InstanceId": "i-imdsv2mon", "Device": "/dev/sda1"}],
            }
        ]
    }
    mock_ec2.describe_security_groups.return_value = {"SecurityGroups": []}

    deployer = Boto3Deployer(
        auth_service=auth,
        iam_client=mock_iam,
        ec2_client=mock_ec2,
        iam_retry_attempts=1,
        iam_retry_delay_seconds=0,
        instance_wait_max_attempts=1,
        instance_wait_delay_seconds=0,
    )
    spec = NormalizedInfrastructureSpec(
        service=AWSService.EC2,
        region="ap-south-1",
        resources=[
            NormalizedEC2Spec(
                name="app-server",
                instance_type="t3.micro",
                region="ap-south-1",
                ami=AMIResolutionResult(ami_id="ami-0ubuntu22", os_preference="Ubuntu 22.04"),
                require_imdsv2=True,
                detailed_monitoring=True,
                storage=StorageSpec(size_gb=8, encrypted=True),
                network=NetworkSpec(
                    deployment_mode=DeploymentMode.PUBLIC,
                    public_ip=False,
                    vpc_id="vpc-0d7185276e8dfb35c",
                    subnet_id="subnet-029d51cfb5f292245",
                ),
            )
        ],
    )
    deploy_out = deployer.deploy_ec2(spec, "dep-imdsv2-mon")
    assert deploy_out["status"] == "SUCCEEDED"
    run_kwargs = mock_ec2.run_instances.call_args.kwargs
    assert run_kwargs["MetadataOptions"]["HttpTokens"] == "required"
    assert run_kwargs["Monitoring"] == {"Enabled": True}

    with patch.object(auth, "get_boto3_client", return_value=mock_ec2):
        verifier = AWSVerificationService(auth_service=auth)
        report = verifier.verify_deployment(
            deployment_id="dep-imdsv2-mon",
            spec=spec,
            resource_ids=["i-imdsv2mon"],
        )
    assert report.verification_status == VerificationStatus.VERIFIED
    prop_names = {c.property_name: c for c in report.checks}
    assert prop_names["IMDSv2 (HttpTokens)"].actual_value == "required"
    assert prop_names["Detailed Monitoring"].actual_value == "enabled"


def test_one_approval_per_deployment_default():
    """One approval per deployment remains the default workflow."""
    sig = inspect.signature(DeploymentService.execute_stage1_deployment)
    assert sig.parameters["require_per_resource_approval"].default is False


def test_no_duplicate_security_group_and_stack_returns_instance_metadata():
    """Stack with SG service_spec + EC2 resource must create only ONE SG and return instance_id/private_ip."""
    parser = AIInfrastructureParser()
    model = InterpretedInfrastructure(
        service=AWSService.EC2,
        region="ap-south-1",
        user_request="Deploy Ubuntu EC2 in existing VPC with a dedicated security group.",
        resources=[
            EC2ResourceSpec(
                name="app-server",
                instance_type="t3.micro",
                os_preference="Ubuntu 22.04",
                network=NetworkSpec(
                    deployment_mode=DeploymentMode.PUBLIC,
                    public_ip=False,
                    vpc_id="vpc-0d7185276e8dfb35c",
                    subnet_id="subnet-029d51cfb5f292245",
                    security_group_ids=[],  # Unlinked initially
                ),
            )
        ],
        service_specs=[
            ServiceResourceItem(
                logical_id="sg-ubuntu-testing",
                service=AWSService.SECURITY_GROUP,
                config={"name": "ubuntu-testing-sg", "vpc_id": "vpc-0d7185276e8dfb35c"},
            )
        ],
    )
    parser._enforce_multi_service_rules(model, model.user_request)
    assert model.resources[0].network.security_group_ids == ["sg-ubuntu-testing"]

    # Also verify Boto3Deployer.deploy_stack creates only ONE SG even if security_group_ids was []
    auth = _make_auth_service()
    mock_iam = MagicMock()
    mock_iam.create_role.return_value = {"Role": {"Arn": "arn:aws:iam::082229155432:role/r"}}
    mock_ec2 = MagicMock()
    mock_ec2.create_security_group.return_value = {"GroupId": "sg-single123"}
    mock_ec2.describe_images.return_value = {"Images": [{"RootDeviceName": "/dev/sda1"}]}
    mock_ec2.run_instances.return_value = {"Instances": [{"InstanceId": "i-stack123", "State": {"Name": "running"}}]}
    mock_ec2.describe_instances.return_value = {
        "Reservations": [
            {
                "Instances": [
                    {
                        "InstanceId": "i-stack123",
                        "State": {"Name": "running"},
                        "PrivateIpAddress": "10.90.2.50",
                        "BlockDeviceMappings": [],
                    }
                ]
            }
        ]
    }
    deployer = Boto3Deployer(
        auth_service=auth,
        iam_client=mock_iam,
        ec2_client=mock_ec2,
        iam_retry_attempts=1,
        iam_retry_delay_seconds=0,
        instance_wait_max_attempts=1,
        instance_wait_delay_seconds=0,
    )
    spec = NormalizedInfrastructureSpec(
        service=AWSService.EC2,
        region="ap-south-1",
        resources=[
            NormalizedEC2Spec(
                name="app-server",
                instance_type="t3.micro",
                region="ap-south-1",
                ami=AMIResolutionResult(ami_id="ami-0ubuntu22", os_preference="Ubuntu 22.04"),
                network=NetworkSpec(
                    deployment_mode=DeploymentMode.PUBLIC,
                    public_ip=False,
                    vpc_id="vpc-0d7185276e8dfb35c",
                    subnet_id="subnet-029d51cfb5f292245",
                    security_group_ids=[],  # Test execution-layer safeguard directly
                ),
            )
        ],
        service_specs=model.service_specs,
    )
    res = deployer.deploy_stack(spec, "dep-single-sg")
    assert res["status"] == "SUCCEEDED"
    assert mock_ec2.create_security_group.call_count == 1
    assert res["instance_id"] == "i-stack123"
    assert res["security_group_id"] == "sg-single123"
    assert res["private_ip"] == "10.90.2.50"
    assert mock_ec2.run_instances.call_args.kwargs["NetworkInterfaces"][0]["Groups"] == ["sg-single123"]


def test_cleanup_handles_already_deleted_resources_idempotently():
    """Cleanup must treat NotFound/NoSuchEntity errors as ALREADY_DELETED instead of FAILED."""
    from botocore.exceptions import ClientError
    from services.boto3_service_handlers import cleanup_resources

    mock_ec2 = MagicMock()
    mock_ec2.terminate_instances.side_effect = ClientError(
        {"Error": {"Code": "InvalidInstanceID.NotFound", "Message": "Not found"}},
        "TerminateInstances",
    )
    mock_ec2.delete_security_group.return_value = {}
    mock_iam = MagicMock()
    mock_iam.get_instance_profile.side_effect = ClientError(
        {"Error": {"Code": "NoSuchEntity", "Message": "Not found"}},
        "GetInstanceProfile",
    )

    clients = {"ec2": mock_ec2, "iam": mock_iam}
    results = cleanup_resources(
        [
            {"type": "ec2_instance", "id": "i-alreadygone"},
            {"type": "security_group", "id": "sg-123"},
            {"type": "iam_instance_profile", "id": "prof-gone"},
        ],
        lambda svc: clients[svc],
    )
    by_id = {r["id"]: r for r in results}
    assert by_id["i-alreadygone"]["status"] == "ALREADY_DELETED"
    assert by_id["sg-123"]["status"] == "DELETED"
    assert by_id["prof-gone"]["status"] == "ALREADY_DELETED"

