import re
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple, Union
from pydantic import BaseModel, Field, field_validator, model_validator


class DeploymentMode(str, Enum):
    PUBLIC = "PUBLIC"
    PRIVATE = "PRIVATE"


class SubnetClassification(str, Enum):
    PUBLIC = "PUBLIC"
    PRIVATE_WITH_NAT = "PRIVATE_WITH_NAT"
    PRIVATE_WITH_EGRESS_ONLY_IGW = "PRIVATE_WITH_EGRESS_ONLY_IGW"
    ISOLATED = "ISOLATED"
    UNKNOWN = "UNKNOWN"


class DeploymentStatus(str, Enum):
    DRAFT = "draft"
    PENDING_APPROVAL = "pending_approval"
    APPROVED = "approved"
    REJECTED = "rejected"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"
    PARTIALLY_DEPLOYED = "partially_deployed"
    EXECUTION_STATUS_UNKNOWN = "execution_status_unknown"


class ApprovalStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    REVOKED = "revoked"


class VerificationStatus(str, Enum):
    NOT_CHECKED = "NOT_CHECKED"
    VERIFIED = "VERIFIED"
    VERIFIED_WITH_WARNINGS = "VERIFIED_WITH_WARNINGS"
    CONFIGURATION_MISMATCH = "CONFIGURATION_MISMATCH"
    RESOURCE_NOT_FOUND = "RESOURCE_NOT_FOUND"
    VERIFICATION_FAILED = "VERIFICATION_FAILED"
    PARTIALLY_VERIFIED = "PARTIALLY_VERIFIED"
    FAILED = "FAILED"
    STALE = "STALE"


class PropertyComparisonResult(str, Enum):
    MATCH = "MATCH"
    MISMATCH = "MISMATCH"
    NOT_FOUND = "NOT_FOUND"
    UNABLE_TO_VERIFY = "UNABLE_TO_VERIFY"
    NOT_APPLICABLE = "NOT_APPLICABLE"


class VerificationSeverity(str, Enum):
    INFO = "INFO"
    WARNING = "WARNING"
    HIGH = "HIGH"
    ERROR = "ERROR"


class PropertyVerificationCheck(BaseModel):
    """Result of an individual property conformance comparison."""
    category: str = Field(description="EC2, EBS, Network, Security Group")
    property_name: str = Field(description="e.g. Instance Type, Storage Size, Public IP")
    expected_value: Any
    actual_value: Any
    result: PropertyComparisonResult
    explanation: Optional[str] = None
    severity: VerificationSeverity = VerificationSeverity.ERROR


class ResourceVerificationDetails(BaseModel):
    """Detailed live AWS state for a specific verified resource."""
    resource_type: str = Field(description="e.g. aws_instance, aws_ebs_volume")
    resource_id: str
    exists: bool = False
    operational_state: str = "unknown"
    checks: List[PropertyVerificationCheck] = Field(default_factory=list)
    raw_details: Dict[str, Any] = Field(default_factory=dict)


class DeploymentVerificationReport(BaseModel):
    """Comprehensive post-deployment live AWS verification and conformance report."""
    deployment_id: str
    aws_account_id: str
    aws_region: str
    verification_status: VerificationStatus
    verified_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    resource_ids: List[str] = Field(default_factory=list)
    checks: List[PropertyVerificationCheck] = Field(default_factory=list)
    resources: List[ResourceVerificationDetails] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    errors: List[str] = Field(default_factory=list)
    is_mock: bool = False
    summary: str = ""


class AWSService(str, Enum):
    EC2 = "ec2"
    S3 = "s3"
    VPC = "vpc"
    RDS = "rds"
    IAM = "iam"
    SECURITY_GROUP = "security_group"
    LAMBDA = "lambda"
    ECS = "ecs"
    ECR = "ecr"
    ALB = "alb"
    CLOUDWATCH = "cloudwatch"
    MULTI_SERVICE = "multi_service"


class VolumeType(str, Enum):
    GP3 = "gp3"
    GP2 = "gp2"
    IO2 = "io2"
    IO1 = "io1"
    STANDARD = "standard"


class StorageSpec(BaseModel):
    """Specification for block or persistent storage."""
    size_gb: int = Field(default=20, ge=1, le=16384, description="Storage size in GiB")
    volume_type: VolumeType = Field(default=VolumeType.GP3, description="EBS volume type")
    encrypted: bool = Field(default=True, description="Whether storage volume is encrypted")
    iops: Optional[int] = Field(default=None, description="Provisioned IOPS if applicable")
    throughput: Optional[int] = Field(default=None, description="Provisioned throughput in MiB/s")


class NetworkSpec(BaseModel):
    """Specification for network placement and public exposure."""
    deployment_mode: DeploymentMode = Field(default=DeploymentMode.PRIVATE, description="Networking mode: PUBLIC or PRIVATE")
    public_ip: bool = Field(default=False, description="Whether a public IP address is assigned")
    vpc_id: Optional[str] = Field(default=None, description="Existing VPC ID reference")
    subnet_id: Optional[str] = Field(default=None, description="Existing Subnet ID reference")
    security_group_ids: List[str] = Field(default_factory=list, description="Existing Security Group IDs")
    allowed_ssh_cidrs: List[str] = Field(default_factory=list, description="CIDR blocks allowed for SSH access")
    use_existing_vpc: bool = Field(default=False, description="Whether user explicitly requested an existing VPC")
    use_existing_subnet: bool = Field(default=False, description="Whether user explicitly requested an existing Subnet")

    @model_validator(mode="before")
    @classmethod
    def sync_deployment_mode(cls, data: Any) -> Any:
        if isinstance(data, dict):
            # If public_ip is True and deployment_mode wasn't specified, infer PUBLIC
            if data.get("public_ip") is True and "deployment_mode" not in data:
                data["deployment_mode"] = DeploymentMode.PUBLIC
            # In PRIVATE mode, public_ip is strictly disabled
            elif data.get("deployment_mode") in (DeploymentMode.PRIVATE, "PRIVATE"):
                data["public_ip"] = False
        return data



class EC2ResourceSpec(BaseModel):
    """Structured specification for an EC2 compute instance."""
    name: str = Field(default="app-server", description="Logical name / Name tag for resource")
    instance_type: str = Field(default="t3.micro", description="AWS EC2 instance type")
    ami_id: Optional[str] = Field(default=None, description="Explicit AMI ID if requested")
    os_preference: str = Field(default="Amazon Linux 2023", description="Target operating system")
    key_name: Optional[str] = Field(default=None, description="SSH key pair name")
    require_imdsv2: bool = Field(default=True, description="Require IMDSv2 (HttpTokens=required)")
    detailed_monitoring: bool = Field(default=True, description="Enable EC2 detailed CloudWatch monitoring")
    storage: StorageSpec = Field(default_factory=StorageSpec)
    network: NetworkSpec = Field(default_factory=NetworkSpec)
    tags: Dict[str, str] = Field(default_factory=dict, description="Resource tags")

    @field_validator("instance_type")
    @classmethod
    def validate_instance_type(cls, v: str) -> str:
        clean = v.strip().lower()
        if not clean or "." not in clean:
            raise ValueError(f"Invalid EC2 instance type format: '{v}' (expected e.g. 't3.micro')")
        return clean

    @field_validator("storage", mode="before")
    @classmethod
    def coerce_storage(cls, v: Any) -> Any:
        if isinstance(v, StorageSpec):
            return v
        if hasattr(v, "model_dump"):
            return v.model_dump()
        return v

    @field_validator("network", mode="before")
    @classmethod
    def coerce_network(cls, v: Any) -> Any:
        if isinstance(v, NetworkSpec):
            return v
        if hasattr(v, "model_dump"):
            return v.model_dump()
        return v


class SubnetSpec(BaseModel):
    """Specification for an AWS VPC Subnet."""
    name: str = "app-subnet"
    vpc_id: Optional[str] = None
    vpc_ref: Optional[str] = None
    cidr_block: str = "10.0.1.0/24"
    availability_zone: Optional[str] = None
    is_public: bool = False
    tags: Dict[str, str] = Field(default_factory=dict)


class VPCSpec(BaseModel):
    """Specification for an AWS VPC with optional subnets, IGW, and route tables."""
    name: str = "app-vpc"
    cidr_block: str = "10.0.0.0/16"
    enable_dns_support: bool = True
    enable_dns_hostnames: bool = True
    create_igw: bool = False
    subnets: List[SubnetSpec] = Field(default_factory=list)
    tags: Dict[str, str] = Field(default_factory=dict)


class SecurityGroupRuleSpec(BaseModel):
    """Ingress or egress rule specification for an AWS Security Group."""
    protocol: str = "tcp"
    from_port: int = Field(ge=-1, le=65535)
    to_port: int = Field(ge=-1, le=65535)
    cidr_blocks: List[str] = Field(default_factory=list)
    description: str = ""


class SecurityGroupSpec(BaseModel):
    """Specification for a standalone AWS Security Group."""
    name: str = "app-sg"
    description: str = "Managed by Cloud-Chat V2"
    vpc_id: Optional[str] = None
    vpc_ref: Optional[str] = None
    ingress_rules: List[SecurityGroupRuleSpec] = Field(default_factory=list)
    egress_rules: List[SecurityGroupRuleSpec] = Field(default_factory=list)
    tags: Dict[str, str] = Field(default_factory=dict)


class IAMRoleSpec(BaseModel):
    """Specification for an AWS IAM Role and optional Instance Profile."""
    name: str = "app-role"
    assume_role_service: str = "ec2.amazonaws.com"
    description: str = "Least-privilege role managed by Cloud-Chat V2"
    managed_policy_arns: List[str] = Field(default_factory=list)
    inline_policies: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
    create_instance_profile: bool = False
    tags: Dict[str, str] = Field(default_factory=dict)


class S3LifecycleRuleSpec(BaseModel):
    """Lifecycle rule specification for an AWS S3 Bucket."""
    id: str = "rule-1"
    prefix: str = ""
    status: str = "Enabled"
    expiration_days: Optional[int] = Field(default=None, ge=1)
    transition_days: Optional[int] = Field(default=None, ge=1)
    transition_storage_class: Optional[str] = None


class S3BucketSpec(BaseModel):
    """Specification for an AWS S3 Bucket."""
    bucket_name: str
    versioning: bool = False
    encrypted: bool = True
    block_public_access: bool = True
    tags: Dict[str, str] = Field(default_factory=dict)
    lifecycle_rules: List[S3LifecycleRuleSpec] = Field(default_factory=list)
    auto_generate_unique_name: bool = False

    @field_validator("bucket_name")
    @classmethod
    def validate_bucket_name_format(cls, v: str) -> str:
        name = (v or "").strip()
        if not name:
            raise ValueError("S3 bucket_name cannot be empty.")
        if len(name) > 63:
            raise ValueError(f"S3 bucket name '{name}' exceeds 63 characters.")
        if not re.match(r"^[a-z0-9][a-z0-9.-]*[a-z0-9]$|^[a-z0-9]{1,2}$", name):
            raise ValueError(
                f"Invalid S3 bucket name '{name}': must contain only lowercase letters, numbers, hyphens, or dots, "
                "and start/end with an alphanumeric character."
            )
        if ".." in name:
            raise ValueError(f"Invalid S3 bucket name '{name}': consecutive dots '..' are not allowed.")
        if re.match(r"^\d{1,3}(?:\.\d{1,3}){3}$", name):
            raise ValueError(f"Invalid S3 bucket name '{name}': must not be formatted as an IP address.")
        return name


class RDSSpec(BaseModel):
    """Specification for an AWS RDS DB Instance."""
    db_identifier: str = "app-db"
    engine: str = "postgres"
    engine_version: Optional[str] = None
    instance_class: str = "db.t3.micro"
    allocated_storage_gb: int = Field(default=20, ge=20, le=65536)
    storage_type: str = "gp3"
    db_name: Optional[str] = None
    master_username: str = "admin"
    vpc_id: Optional[str] = None
    vpc_ref: Optional[str] = None
    subnet_ids: List[str] = Field(default_factory=list)
    subnet_refs: List[str] = Field(default_factory=list)
    security_group_ids: List[str] = Field(default_factory=list)
    security_group_refs: List[str] = Field(default_factory=list)
    publicly_accessible: bool = False
    multi_az: bool = False
    storage_encrypted: bool = True
    backup_retention_period: int = Field(default=7, ge=0, le=35)
    deletion_protection: bool = True
    skip_final_snapshot: bool = False
    final_snapshot_identifier: Optional[str] = None
    parameter_group_name: Optional[str] = None
    parameters: Dict[str, str] = Field(default_factory=dict)
    tags: Dict[str, str] = Field(default_factory=dict)

    @field_validator("engine")
    @classmethod
    def validate_engine(cls, v: str) -> str:
        clean = (v or "").strip().lower()
        if clean in ("postgresql", "postgres"):
            return "postgres"
        if clean == "mysql":
            return "mysql"
        raise ValueError(f"Unsupported RDS engine '{v}'. Supported engines: 'mysql', 'postgres'.")

    @field_validator("db_identifier")
    @classmethod
    def validate_db_identifier(cls, v: str) -> str:
        clean = (v or "").strip().lower()
        if not clean or len(clean) > 63 or not re.match(r"^[a-z][a-z0-9-]*$", clean) or "--" in clean or clean.endswith("-"):
            raise ValueError(
                f"Invalid RDS db_identifier '{v}': must be 1-63 lowercase alphanumeric/hyphen chars, "
                "start with a letter, and not end with '-' or contain '--'."
            )
        return clean


SUPPORTED_LAMBDA_RUNTIMES = (
    "python3.9",
    "python3.10",
    "python3.11",
    "python3.12",
    "python3.13",
    "nodejs18.x",
    "nodejs20.x",
    "nodejs22.x",
)


class LambdaSpec(BaseModel):
    """Specification for an AWS Lambda Function."""
    function_name: str = "app-function"
    description: str = ""
    runtime: str = "python3.12"
    handler: str = "index.handler"
    architecture: str = "x86_64"
    role_arn: Optional[str] = None
    role_ref: Optional[str] = None
    memory_size: int = Field(default=128, ge=128, le=10240)
    timeout: int = Field(default=30, ge=1, le=900)
    ephemeral_storage_mb: int = Field(default=512, ge=512, le=10240)
    environment: Dict[str, str] = Field(default_factory=dict)
    subnet_ids: List[str] = Field(default_factory=list)
    subnet_refs: List[str] = Field(default_factory=list)
    security_group_ids: List[str] = Field(default_factory=list)
    security_group_refs: List[str] = Field(default_factory=list)
    image_uri: Optional[str] = None
    s3_bucket: Optional[str] = None
    s3_key: Optional[str] = None
    inline_code: Optional[str] = None
    zip_bytes_b64: Optional[str] = None
    log_group_ref: Optional[str] = None
    tags: Dict[str, str] = Field(default_factory=dict)

    @field_validator("function_name")
    @classmethod
    def validate_function_name(cls, v: str) -> str:
        clean = (v or "").strip()
        if not clean or len(clean) > 64 or not re.match(r"^[a-zA-Z0-9-_]+$", clean):
            raise ValueError(
                f"Invalid Lambda function_name '{v}': must be 1-64 chars matching [a-zA-Z0-9-_]."
            )
        return clean

    @field_validator("runtime")
    @classmethod
    def validate_runtime(cls, v: str) -> str:
        clean = (v or "").strip().lower()
        if clean not in SUPPORTED_LAMBDA_RUNTIMES:
            raise ValueError(
                f"Unsupported Lambda runtime '{v}'. Supported runtimes: {', '.join(SUPPORTED_LAMBDA_RUNTIMES)}."
            )
        return clean

    @field_validator("architecture")
    @classmethod
    def validate_architecture(cls, v: str) -> str:
        clean = (v or "").strip().lower()
        if clean not in ("x86_64", "arm64"):
            raise ValueError(f"Invalid Lambda architecture '{v}': must be 'x86_64' or 'arm64'.")
        return clean


FARGATE_CPU_MEMORY_MAP: Dict[str, Tuple[str, ...]] = {
    "256": ("512", "1024", "2048"),
    "512": ("1024", "2048", "3072", "4096"),
    "1024": ("2048", "3072", "4096", "5120", "6144", "7168", "8192"),
    "2048": tuple(str(m) for m in range(4096, 16385, 1024)),
    "4096": tuple(str(m) for m in range(8192, 30721, 1024)),
    "8192": tuple(str(m) for m in range(16384, 61441, 4096)),
    "16384": tuple(str(m) for m in range(32768, 122881, 8192)),
}


class ECRRepositorySpec(BaseModel):
    """Specification for an AWS ECR Repository."""
    repository_name: str
    image_tag_mutability: str = "MUTABLE"
    scan_on_push: bool = True
    encrypted: bool = True
    reuse_existing: bool = False
    tags: Dict[str, str] = Field(default_factory=dict)

    @field_validator("repository_name")
    @classmethod
    def validate_repository_name(cls, v: str) -> str:
        clean = (v or "").strip()
        if not clean or len(clean) < 2 or len(clean) > 256 or not re.match(r"^[a-z0-9]+(?:[._/-][a-z0-9]+)*$", clean):
            raise ValueError(
                f"Invalid ECR repository_name '{v}': must be 2-256 lowercase alphanumeric chars with '.', '_', '-', or '/'."
            )
        return clean

    @field_validator("image_tag_mutability")
    @classmethod
    def validate_mutability(cls, v: str) -> str:
        clean = (v or "").strip().upper()
        if clean not in ("MUTABLE", "IMMUTABLE"):
            raise ValueError(f"Invalid image_tag_mutability '{v}': must be 'MUTABLE' or 'IMMUTABLE'.")
        return clean


class ECSSpec(BaseModel):
    """Specification for an AWS ECS Cluster, Fargate Task Definition, and Service."""
    cluster_name: str = "app-cluster"
    service_name: str = "app-service"
    task_family: str = "app-task"
    container_name: str = "app"
    image: Optional[str] = None
    ecr_ref: Optional[str] = None
    container_port: int = Field(default=80, ge=1, le=65535)
    cpu: str = "256"
    memory: str = "512"
    desired_count: int = Field(default=1, ge=0, le=100)
    execution_role_arn: Optional[str] = None
    execution_role_ref: Optional[str] = None
    task_role_arn: Optional[str] = None
    task_role_ref: Optional[str] = None
    environment: Dict[str, str] = Field(default_factory=dict)
    health_check: Optional[Dict[str, Any]] = None
    vpc_id: Optional[str] = None
    vpc_ref: Optional[str] = None
    subnet_ids: List[str] = Field(default_factory=list)
    subnet_refs: List[str] = Field(default_factory=list)
    security_group_ids: List[str] = Field(default_factory=list)
    security_group_refs: List[str] = Field(default_factory=list)
    assign_public_ip: bool = False
    target_group_arn: Optional[str] = None
    target_group_ref: Optional[str] = None
    load_balancer_container_name: Optional[str] = None
    load_balancer_container_port: Optional[int] = Field(default=None, ge=1, le=65535)
    log_group_name: Optional[str] = None
    log_group_ref: Optional[str] = None
    tags: Dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_fargate_cpu_memory(self) -> "ECSSpec":
        cpu_str = str(self.cpu).strip()
        mem_str = str(self.memory).strip()
        valid_mems = FARGATE_CPU_MEMORY_MAP.get(cpu_str)
        if not valid_mems:
            raise ValueError(
                f"Unsupported Fargate CPU '{cpu_str}'. Supported values: {', '.join(FARGATE_CPU_MEMORY_MAP.keys())}."
            )
        if mem_str not in valid_mems:
            raise ValueError(
                f"Incompatible Fargate memory '{mem_str}' MB for CPU '{cpu_str}'. "
                f"Valid memory values for CPU {cpu_str}: {', '.join(valid_mems)}."
            )
        self.cpu = cpu_str
        self.memory = mem_str
        return self


class CloudWatchLogGroupSpec(BaseModel):
    """Specification for an AWS CloudWatch Log Group and optional Metric Alarm."""
    log_group_name: str
    retention_in_days: Optional[int] = 14
    alarm_name: Optional[str] = None
    alarm_metric_name: Optional[str] = None
    alarm_namespace: Optional[str] = None
    alarm_threshold: Optional[float] = None
    tags: Dict[str, str] = Field(default_factory=dict)


_ACM_CERT_ARN_RE = re.compile(r"^arn:aws[a-z-]*:acm:[a-z0-9-]+:\d{12}:certificate/[a-zA-Z0-9-]+$")


class ALBTargetGroupSpec(BaseModel):
    """Specification for an AWS ELBv2 Target Group."""
    name: str = "app-tg"
    protocol: str = "HTTP"
    port: int = Field(default=80, ge=1, le=65535)
    target_type: str = "ip"
    health_check_path: str = "/"
    health_check_protocol: str = "HTTP"
    health_check_interval_seconds: int = Field(default=30, ge=5, le=300)
    health_check_timeout_seconds: int = Field(default=5, ge=2, le=120)
    healthy_threshold_count: int = Field(default=2, ge=2, le=10)
    unhealthy_threshold_count: int = Field(default=2, ge=2, le=10)

    @field_validator("target_type")
    @classmethod
    def validate_target_type(cls, v: str) -> str:
        clean = (v or "").strip().lower()
        if clean not in ("ip", "instance"):
            raise ValueError(f"Unsupported ALB target_type '{v}': must be 'ip' (Fargate) or 'instance'.")
        return clean

    @field_validator("protocol", "health_check_protocol")
    @classmethod
    def validate_http_protocol(cls, v: str) -> str:
        clean = (v or "").strip().upper()
        if clean not in ("HTTP", "HTTPS"):
            raise ValueError(f"Unsupported ALB target group protocol '{v}': must be 'HTTP' or 'HTTPS'.")
        return clean


class ALBListenerRuleSpec(BaseModel):
    """Specification for an AWS ELBv2 Listener Rule."""
    priority: int = Field(default=100, ge=1, le=50000)
    path_patterns: List[str] = Field(default_factory=list)
    host_headers: List[str] = Field(default_factory=list)
    target_group_name: Optional[str] = None


class ALBListenerSpec(BaseModel):
    """Specification for an AWS ELBv2 Listener."""
    protocol: str = "HTTP"
    port: int = Field(default=80, ge=1, le=65535)
    certificate_arn: Optional[str] = None
    target_group_name: Optional[str] = None
    rules: List[ALBListenerRuleSpec] = Field(default_factory=list)

    @field_validator("protocol")
    @classmethod
    def validate_listener_protocol(cls, v: str) -> str:
        clean = (v or "").strip().upper()
        if clean not in ("HTTP", "HTTPS"):
            raise ValueError(f"Unsupported ALB listener protocol '{v}': must be 'HTTP' or 'HTTPS'.")
        return clean

    @model_validator(mode="after")
    def validate_https_certificate(self) -> "ALBListenerSpec":
        if self.protocol == "HTTPS":
            if not self.certificate_arn or not _ACM_CERT_ARN_RE.match(self.certificate_arn.strip()):
                raise ValueError(
                    "HTTPS ALB listener requires a valid user-supplied ACM certificate ARN "
                    "(arn:aws:acm:<region>:<account>:certificate/<id>)."
                )
        return self


class ALBSpec(BaseModel):
    """Specification for an AWS Application Load Balancer (ALB)."""
    name: str = "app-alb"
    scheme: str = "internet-facing"
    load_balancer_type: str = "application"
    ip_address_type: str = "ipv4"
    vpc_id: Optional[str] = None
    vpc_ref: Optional[str] = None
    subnet_ids: List[str] = Field(default_factory=list)
    subnet_refs: List[str] = Field(default_factory=list)
    security_group_ids: List[str] = Field(default_factory=list)
    security_group_refs: List[str] = Field(default_factory=list)
    target_groups: List[ALBTargetGroupSpec] = Field(default_factory=lambda: [ALBTargetGroupSpec()])
    listeners: List[ALBListenerSpec] = Field(default_factory=lambda: [ALBListenerSpec()])
    tags: Dict[str, str] = Field(default_factory=dict)

    @field_validator("name")
    @classmethod
    def validate_alb_name(cls, v: str) -> str:
        clean = (v or "").strip()
        if (
            not clean
            or len(clean) > 32
            or not re.match(r"^[a-zA-Z0-9-]+$", clean)
            or clean.startswith("-")
            or clean.endswith("-")
            or clean.lower().startswith("internal-")
        ):
            raise ValueError(
                f"Invalid ALB name '{v}': must be 1-32 alphanumeric/hyphen chars, "
                "cannot start/end with '-', and cannot start with 'internal-'."
            )
        return clean

    @field_validator("load_balancer_type")
    @classmethod
    def validate_lb_type(cls, v: str) -> str:
        clean = (v or "").strip().lower()
        if clean != "application":
            raise ValueError(
                f"Unsupported load_balancer_type '{v}': only 'application' (ALB) is supported in this phase."
            )
        return clean

    @field_validator("scheme")
    @classmethod
    def validate_scheme(cls, v: str) -> str:
        clean = (v or "").strip().lower()
        if clean not in ("internet-facing", "internal"):
            raise ValueError(f"Invalid ALB scheme '{v}': must be 'internet-facing' or 'internal'.")
        return clean

    @field_validator("ip_address_type")
    @classmethod
    def validate_ip_type(cls, v: str) -> str:
        clean = (v or "").strip().lower()
        if clean != "ipv4":
            raise ValueError(f"Unsupported ip_address_type '{v}': only 'ipv4' is supported.")
        return clean


class ServiceResourceItem(BaseModel):
    """Generic dependency-aware resource item for multi-service specifications."""
    logical_id: str
    service: AWSService
    depends_on: List[str] = Field(default_factory=list)
    config: Dict[str, Any] = Field(default_factory=dict)


class InterpretedInfrastructure(BaseModel):
    """Validated output from AI interpretation representing structured user requirements."""
    service: AWSService = Field(default=AWSService.EC2, description="Target AWS service")
    region: str = Field(default="us-east-1", description="Target AWS region")
    resources: List[EC2ResourceSpec] = Field(default_factory=list, description="List of EC2 resources to deploy")
    service_specs: List[ServiceResourceItem] = Field(default_factory=list, description="Multi-service resource specifications")
    assumptions: List[str] = Field(default_factory=list, description="Assumptions made where user was not explicit")
    missing_information: List[str] = Field(default_factory=list, description="Essential information missing")
    requires_clarification: bool = Field(default=False, description="Whether execution must pause for clarification")
    clarification_question: Optional[str] = Field(default=None, description="Question asked to the user")
    user_request: str = Field(description="Original natural-language input")


class PlannerReadinessStatus(str, Enum):
    READY = "Ready"
    NEEDS_USER_INPUT = "Needs User Input"
    VALIDATION_FAILED = "Validation Failed"
    AWS_LOOKUP_UNAVAILABLE = "AWS Lookup Unavailable"


class DependencyStatus(str, Enum):
    SATISFIED = "satisfied"
    REQUIRES_SELECTION = "requires_selection"
    DEFAULT_AVAILABLE = "default_available"
    OPTIONAL = "optional"
    UNRESOLVED = "unresolved"


class DependencyItem(BaseModel):
    """Represents a specific dependency required for infrastructure provisioning."""
    name: str = Field(description="Name of the dependency e.g. VPC, Subnet, AMI")
    required: bool = Field(default=True, description="Whether this dependency is strictly required")
    status: DependencyStatus = Field(default=DependencyStatus.UNRESOLVED)
    value: Optional[str] = Field(default=None, description="Resolved identifier or value")
    source: str = Field(default="unresolved", description="Source: user_supplied, aws_discovered, safe_default")
    message: Optional[str] = Field(default=None, description="Actionable message or explanation")


class SubnetDetail(BaseModel):
    """Detailed AWS Subnet metadata and routing classification."""
    subnet_id: str
    vpc_id: str
    cidr: str
    availability_zone: str
    classification: SubnetClassification = SubnetClassification.UNKNOWN
    route_table_id: Optional[str] = None
    map_public_ip_on_launch: bool = False
    explanation: Optional[str] = None
    label: str = ""


class AMIResolutionResult(BaseModel):
    """Result of AMI resolution."""
    ami_id: Optional[str] = Field(default=None, description="AWS AMI ID e.g. ami-0123456789abcdef0")
    image_name: Optional[str] = Field(default=None, description="AMI Name / description")
    os_preference: str = Field(default="Amazon Linux 2023", description="Target operating system")
    architecture: str = Field(default="x86_64", description="CPU Architecture: x86_64 or arm64")
    owner: Optional[str] = Field(default=None, description="Image owner account or alias")
    creation_date: Optional[str] = Field(default=None, description="Creation timestamp of AMI")
    is_explicit: bool = Field(default=False, description="Whether AMI ID was explicitly provided by user")
    status: str = Field(default="resolved", description="Status: resolved, unresolved, lookup_failed")
    message: Optional[str] = Field(default=None, description="Resolution notes or error message")


class CostItem(BaseModel):
    """Cost breakdown for a specific infrastructure component."""
    resource_type: str = Field(description="e.g. EC2 Instance (t3.micro), EBS Volume (8 GB gp3)")
    hourly_cost: float = Field(default=0.0)
    monthly_cost: float = Field(default=0.0)
    notes: str = Field(default="")


class CostEstimate(BaseModel):
    """Transparent cost estimate for planned infrastructure."""
    region: str
    total_hourly_cost: float = 0.0
    total_monthly_cost: float = 0.0
    stopped_monthly_cost: float = 0.0
    items: List[CostItem] = Field(default_factory=list)
    assumptions: List[str] = Field(default_factory=list)
    currency: str = "USD"
    hours_per_month: int = 730
    pricing_source: str = "AWS Standard Regional Pricing Reference"
    is_available: bool = True
    disclaimer: str = (
        "Estimate is approximate based on standard on-demand regional rates for 730 hours/month. "
        "Actual AWS bills depend on real running hours, data transfer, and account-specific discounts."
    )


class NormalizedEC2Spec(BaseModel):
    """Normalized, validated specification for an EC2 compute instance."""
    name: str = "app-server"
    instance_type: str = "t3.micro"
    region: str = "us-east-1"
    ami: AMIResolutionResult = Field(default_factory=AMIResolutionResult)
    require_imdsv2: bool = Field(default=True, description="Require IMDSv2 (HttpTokens=required)")
    detailed_monitoring: bool = Field(default=True, description="Enable EC2 detailed CloudWatch monitoring")
    storage: StorageSpec = Field(default_factory=StorageSpec)
    network: NetworkSpec = Field(default_factory=NetworkSpec)
    tags: Dict[str, str] = Field(default_factory=dict)

    @field_validator("storage", mode="before")
    @classmethod
    def coerce_storage(cls, v: Any) -> Any:
        if isinstance(v, StorageSpec):
            return v
        if hasattr(v, "model_dump"):
            return v.model_dump()
        return v

    @field_validator("network", mode="before")
    @classmethod
    def coerce_network(cls, v: Any) -> Any:
        if isinstance(v, NetworkSpec):
            return v
        if hasattr(v, "model_dump"):
            return v.model_dump()
        return v

    @field_validator("ami", mode="before")
    @classmethod
    def coerce_ami(cls, v: Any) -> Any:
        if isinstance(v, AMIResolutionResult):
            return v
        if hasattr(v, "model_dump"):
            return v.model_dump()
        return v


class NormalizedInfrastructureSpec(BaseModel):
    """Fully normalized and validated infrastructure specification."""
    service: AWSService = AWSService.EC2
    region: str = "us-east-1"
    resources: List[NormalizedEC2Spec] = Field(default_factory=list)
    service_specs: List[ServiceResourceItem] = Field(default_factory=list)
    dependency_order: List[str] = Field(default_factory=list)
    assumptions: List[str] = Field(default_factory=list)
    user_request: str = ""


class PlannerResult(BaseModel):
    """Final output produced by the Infrastructure Planner."""
    readiness: PlannerReadinessStatus
    normalized_spec: Optional[NormalizedInfrastructureSpec] = None
    dependencies: List[DependencyItem] = Field(default_factory=list)
    ami_resolution: Optional[AMIResolutionResult] = None
    cost_estimate: Optional[CostEstimate] = None
    assumptions: List[str] = Field(default_factory=list)
    missing_information: List[str] = Field(default_factory=list)
    validation_errors: List[str] = Field(default_factory=list)



class SecurityFinding(BaseModel):
    """Specific finding from Checkov or deterministic security policy scanning."""
    rule_id: str = Field(description="e.g. CKV_AWS_PUBLIC_IP, CKV_AWS_EBS_ENCRYPTION, CKV_AWS_88, CKV_AWS_382, CKV2_AWS_41")
    title: str = Field(description="Human-readable rule title")
    severity: str = Field(default="HIGH", description="HIGH, MEDIUM, LOW, INFO")
    resource: str = Field(description="Resource identifier, e.g. aws_instance.app_server")
    status: str = Field(default="FAILED", description="PASSED or FAILED")
    explanation: str = Field(description="Security explanation of the finding")
    remediation: str = Field(description="Recommended action to remediate the vulnerability")
    disposition: str = Field(default="UNRESOLVED", description="REMEDIATED, ACCEPTED_RISK, or UNRESOLVED")
    rationale: Optional[str] = Field(default=None, description="Security rationale for accepted risk or remediation details")


class SecurityScanResult(BaseModel):
    """Aggregated security scan results."""
    passed_checks: int = Field(default=0)
    failed_checks: int = Field(default=0)
    findings: List[SecurityFinding] = Field(default_factory=list)
    scanner: str = Field(default="checkov", description="checkov or policy_engine")
    summary: str = Field(default="Security scan completed successfully.")
    remediated_findings: List[SecurityFinding] = Field(default_factory=list)
    accepted_findings: List[SecurityFinding] = Field(default_factory=list)
    unresolved_findings: List[SecurityFinding] = Field(default_factory=list)


class TerraformExecutionStage(str, Enum):
    CONFIG_GENERATION = "CONFIG_GENERATION"
    FORMAT = "FORMAT"
    INIT = "INIT"
    VALIDATE = "VALIDATE"
    SECURITY_SCAN = "SECURITY_SCAN"
    PLAN = "PLAN"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class TerraformPlanResult(BaseModel):
    """Output from the Terraform execution and planning pipeline."""
    deployment_id: str
    workspace_dir: str
    stage: TerraformExecutionStage = TerraformExecutionStage.COMPLETED
    format_passed: bool = True
    init_passed: bool = True
    validation_passed: bool = True
    plan_passed: bool = True
    to_add: int = 0
    to_change: int = 0
    to_destroy: int = 0
    is_destructive: bool = False
    plan_hash: str = ""
    plan_artifact_hash: str = ""
    plan_file_path: Optional[str] = None
    security_scan: SecurityScanResult = Field(default_factory=SecurityScanResult)
    actions: List[Dict[str, Any]] = Field(default_factory=list)
    error_message: Optional[str] = None
    execution_logs: str = ""
    is_mock_plan: bool = False


DeploymentPlanResult = TerraformPlanResult


class AWSAuthMethod(str, Enum):
    ACCESS_KEY = "access_key"
    PROFILE = "profile"
    DEFAULT_CHAIN = "default_chain"


class AWSIdentity(BaseModel):
    """Authenticated AWS caller identity verified through STS GetCallerIdentity."""
    account_id: str = Field(description="12-digit AWS Account ID")
    arn: str = Field(description="Full AWS Identity ARN")
    user_id: str = Field(description="Unique AWS Principal User ID")
    region: str = Field(default="us-east-1", description="Active AWS Region")
    auth_method: AWSAuthMethod = Field(default=AWSAuthMethod.ACCESS_KEY)
    profile_name: Optional[str] = Field(default=None, description="AWS CLI named profile if applicable")
    is_valid: bool = Field(default=True)
    error_message: Optional[str] = Field(default=None)


class DeploymentRecord(BaseModel):
    """Domain model for a deployment record stored in SQLite."""
    deployment_id: str
    user_request: str
    service: str = "ec2"
    status: DeploymentStatus = DeploymentStatus.DRAFT
    approval_status: ApprovalStatus = ApprovalStatus.PENDING
    plan_hash: Optional[str] = None
    parsed_intent: Optional[Dict[str, Any]] = None
    normalized_spec: Optional[Dict[str, Any]] = None
    plan_summary: Optional[Dict[str, Any]] = None
    aws_resource_ids: Optional[List[str]] = Field(default_factory=list)
    verification_status: VerificationStatus = VerificationStatus.NOT_CHECKED
    verification_details: Optional[Dict[str, Any]] = None
    error_message: Optional[str] = None

    # M5 Audit & Execution Metadata (Strictly non-secret)
    aws_account_id: Optional[str] = None
    aws_identity_arn: Optional[str] = None
    aws_region: Optional[str] = None
    execution_mode: str = "mock"
    credential_source_type: Optional[str] = None
    approved_at: Optional[datetime] = None
    execution_started_at: Optional[datetime] = None
    execution_completed_at: Optional[datetime] = None
    terraform_exit_code: Optional[int] = None
    execution_logs: Optional[str] = None

    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

