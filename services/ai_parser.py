import json
import re
from typing import Any, Dict, Optional
from config import config
from core.exceptions import AIParserError, ConfigurationError, ValidationError
from core.models import (
    AWSService,
    DeploymentMode,
    EC2ResourceSpec,
    InterpretedInfrastructure,
    NetworkSpec,
    StorageSpec,
    VolumeType,
)

REGION_MAPPINGS = {
    "mumbai": "ap-south-1",
    "n. virginia": "us-east-1",
    "virginia": "us-east-1",
    "ohio": "us-east-2",
    "oregon": "us-west-2",
    "ireland": "eu-west-1",
    "frankfurt": "eu-central-1",
    "singapore": "ap-southeast-1",
    "tokyo": "ap-northeast-1",
    "sydney": "ap-southeast-2",
    "london": "eu-west-2",
}

SYSTEM_PROMPT = """You are an expert AWS cloud infrastructure interpreter.
Convert the user's natural-language infrastructure request into a structured JSON representation matching the schema below.

JSON SCHEMA:
{
  "service": "ec2",
  "region": "ap-south-1",
  "resources": [
    {
      "name": "app-server",
      "instance_type": "t3.micro",
      "ami_id": null,
      "os_preference": "Amazon Linux 2023",
      "key_name": null,
      "require_imdsv2": true,
      "detailed_monitoring": true,
      "storage": {
        "size_gb": 8,
        "volume_type": "gp3",
        "encrypted": true,
        "iops": null,
        "throughput": null
      },
      "network": {
        "deployment_mode": "PRIVATE",
        "public_ip": false,
        "vpc_id": null,
        "subnet_id": null,
        "security_group_ids": [],
        "allowed_ssh_cidrs": [],
        "use_existing_vpc": false,
        "use_existing_subnet": false
      },
      "tags": {}
    }
  ],
  "service_specs": [],
  "assumptions": [
    "Enabled EBS gp3 volume encryption by default"
  ],
  "missing_information": [],
  "requires_clarification": false,
  "clarification_question": null
}

RULES:
1. ONLY return a single valid JSON object. Do not include markdown preamble, postamble or explanations.
2. Supported services: 'ec2', 'vpc', 'iam', 'security_group', 's3', 'rds', 'lambda', 'ecr', 'ecs', 'alb', 'cloudwatch', 'multi_service'.
   - For EC2-only requests, populate "resources" using the EC2 schema above and leave "service_specs" as [].
   - For non-EC2 or multi-service requests, populate "service_specs" with items: {"logical_id": "<unique-id>", "service": "<service>", "depends_on": ["<logical_id>"], "config": {<service-fields>}}. Leave "resources" as [] unless EC2 is also included.
   - Supported service_specs config keys:
     * vpc: {"name", "cidr_block", "enable_dns_support", "enable_dns_hostnames", "create_igw", "subnets": [{"name", "cidr_block", "availability_zone", "is_public"}], "tags"}
     * security_group: {"name", "description", "vpc_id", "vpc_ref", "ingress_rules": [{"protocol", "from_port", "to_port", "cidr_blocks", "description"}], "egress_rules": [...], "tags"}
     * iam: {"name", "assume_role_service", "managed_policy_arns", "create_instance_profile", "tags"}
     * s3: {"bucket_name", "versioning", "encrypted", "block_public_access", "tags", "lifecycle_rules": [{"id", "prefix", "status", "expiration_days", "transition_days", "transition_storage_class"}]}
     * rds: {"db_identifier", "engine", "engine_version", "instance_class", "allocated_storage_gb", "storage_type", "db_name", "master_username", "vpc_id", "vpc_ref", "subnet_ids", "subnet_refs", "security_group_ids", "security_group_refs", "publicly_accessible", "multi_az", "storage_encrypted", "backup_retention_period", "deletion_protection", "parameters", "tags"}
     * lambda: {"function_name", "description", "runtime", "handler", "architecture", "role_arn", "role_ref", "memory_size", "timeout", "ephemeral_storage_mb", "environment", "subnet_ids", "subnet_refs", "security_group_ids", "security_group_refs", "image_uri", "s3_bucket", "s3_key", "inline_code", "zip_bytes_b64", "log_group_ref", "tags"}
     * ecr: {"repository_name", "image_tag_mutability", "scan_on_push", "encrypted", "reuse_existing", "tags"}
     * ecs: {"cluster_name", "service_name", "task_family", "container_name", "image", "ecr_ref", "container_port", "cpu", "memory", "desired_count", "execution_role_arn", "execution_role_ref", "task_role_arn", "task_role_ref", "environment", "health_check", "vpc_id", "vpc_ref", "subnet_ids", "subnet_refs", "security_group_ids", "security_group_refs", "assign_public_ip", "target_group_arn", "target_group_ref", "load_balancer_container_name", "load_balancer_container_port", "log_group_name", "log_group_ref", "tags"}
     * alb: {"name", "scheme", "load_balancer_type", "ip_address_type", "vpc_id", "vpc_ref", "subnet_ids", "subnet_refs", "security_group_ids", "security_group_refs", "target_groups": [{"name", "protocol", "port", "target_type", "health_check_path", "health_check_protocol", "health_check_interval_seconds", "health_check_timeout_seconds", "healthy_threshold_count", "unhealthy_threshold_count"}], "listeners": [{"protocol", "port", "certificate_arn", "target_group_name", "rules": [{"priority", "path_patterns", "host_headers", "target_group_name"}]}], "tags"}
     * cloudwatch: {"log_group_name", "retention_in_days", "alarm_name", "alarm_metric_name", "alarm_namespace", "alarm_threshold", "tags"}
   - Use "<logical_id>" in *_ref fields and "depends_on" when linking new resources in the same request. NEVER invent fake AWS IDs (vpc-..., subnet-..., arn:aws:iam::...).
3. Region conversion: Common names must map to valid AWS region codes (e.g. 'Mumbai' -> 'ap-south-1', 'Virginia' -> 'us-east-1'). If unspecified, use the default provided in user request or 'us-east-1'.
4. Safe defaults:
   - If storage volume type is omitted, default to 'gp3' with encrypted=true.
   - If public/private IP is omitted, default to public_ip=false (safe private default).
   - If user explicitly requested 'private' OR explicitly requested no public IP (e.g. 'do not assign a public IP', 'no public IP', 'without public IP'), strictly ensure public_ip=false even when using a public subnet.
   - Preserve the requested operating system in os_preference (e.g. 'Ubuntu 22.04', 'Ubuntu 24.04', 'Amazon Linux 2023'). Never silently substitute Amazon Linux when Ubuntu or another OS is requested.
   - Preserve require_imdsv2=true when IMDSv2 is required, and detailed_monitoring=true when detailed monitoring is requested.
5. EXISTING VPC / SUBNET RULES (CRITICAL):
   - If the user explicitly mentions 'existing VPC', 'my VPC', or similar:
     * Set use_existing_vpc=true.
     * If an explicit VPC ID (e.g. 'vpc-0123456789abcdef0') is provided in the prompt, set vpc_id to that ID.
     * If NO VPC ID was provided, set vpc_id to null, DO NOT invent a synthetic ID, DO NOT assume default VPC, add 'Existing VPC ID or selection required' to 'missing_information', and set requires_clarification=true.
   - If the user explicitly mentions 'existing subnet', 'my subnet', or similar:
     * Set use_existing_subnet=true.
     * If an explicit subnet ID is provided, set subnet_id to that ID.
     * If NO subnet ID was provided, set subnet_id to null, DO NOT invent a synthetic ID, add 'Existing Subnet ID or selection required' to 'missing_information', and set requires_clarification=true.
   - NEVER silently select the default VPC when the user requested an existing VPC! Remove any assumption claiming default VPC is used in that case.
   - When clarification is required for missing VPC/subnet, set clarification_question asking the user to provide or select the existing VPC and Subnet IDs.
6. TAGS:
   - Do NOT add arbitrary tags like {"Environment": "Production"} unless explicitly requested by the user. Leave tags as {} if no tags were asked for.
7. Clearly list every legitimate assumption in 'assumptions'.
8. RESOURCE & SUBNET NAMING (CRITICAL):
   - Copy explicitly provided VPC and subnet names exactly as written by the user (e.g., 'cc-stage1-vpc', 'cc-stage1-private-a', 'cc-stage1-public-b').
   - NEVER replace user-supplied names with generic names such as 'my-vpc', 'private-subnet', or 'public-subnet'.
   - Do NOT invent or rename explicitly supplied resource names. Only use default naming when the user did not provide a name.
9. S3 BUCKET RULES:
   - Recognize S3 bucket requests (e.g. backups, logs, private bucket with versioning, encrypted bucket with tags, lifecycle rules).
   - Default encrypted=true (SSE-S3) and block_public_access=true unless explicitly requested otherwise.
   - Set versioning=true only when explicitly requested (e.g. 'versioning enabled', 'with versioning').
   - Never invent bucket names, tags, or lifecycle_rules. If no bucket name is provided, set bucket_name to "" and add 'S3 bucket name required' to missing_information with requires_clarification=true.
10. RDS DATABASE RULES:
   - Supported engines: 'mysql', 'postgres'.
   - Safe defaults: publicly_accessible=false (private), storage_encrypted=true, storage_type='gp3', backup_retention_period=7, deletion_protection=true, multi_az=false.
   - NEVER invent or include passwords or secrets in JSON.
   - If existing VPC/subnets are requested without IDs, set requires_clarification=true and ask for VPC/subnet selection.
11. LAMBDA FUNCTION RULES:
   - Supported runtimes: python3.9, python3.10, python3.11, python3.12, python3.13, nodejs18.x, nodejs20.x, nodejs22.x.
   - Architecture: 'x86_64' (default) or 'arm64'.
   - NEVER invent function code, environment variables, IAM permissions (never grant AdministratorAccess), or VPC configuration.
   - If no code/package (inline_code, zip_bytes_b64, s3_bucket+s3_key, image_uri) is provided, set requires_clarification=true and add 'Lambda deployment code or container image required' to missing_information.
12. ECR & ECS FARGATE RULES:
   - ECS uses Fargate launch type only (networkMode='awsvpc').
   - Normalize Fargate CPU/memory strings (e.g. '1 vCPU' -> '1024', '2 GB' -> '2048').
   - NEVER invent Docker image URIs, container code, environment variables, IAM permissions, or VPC/subnet IDs.
   - If neither image nor ecr_ref is provided for ECS, set requires_clarification=true and add 'Container image URI or ECR reference required for ECS' to missing_information.
13. APPLICATION LOAD BALANCER (ALB) RULES:
   - Application Load Balancer only (load_balancer_type='application', ip_address_type='ipv4'). Do not create Network or Gateway Load Balancers.
   - Scheme: 'internet-facing' or 'internal'. Target type 'ip' for ECS Fargate.
   - HTTPS listener requires a user-supplied ACM certificate_arn; NEVER invent certificate ARNs, VPC IDs, subnet IDs, or security group IDs.
   - If required subnets (>=2 AZs) or HTTPS certificate_arn are missing, set requires_clarification=true.
"""


_NO_PUBLIC_IP_PATTERN = re.compile(
    r"(?:"
    r"do\s+not\s+assign\s+(?:a\s+)?public\s+ip"
    r"|don'?t\s+assign\s+(?:a\s+)?public\s+ip"
    r"|no\s+public\s+ip"
    r"|without\s+(?:a\s+)?public\s+ip"
    r"|disable\s+public\s+ip"
    r"|public[_\s]ip\s*[:=]\s*(?:false|disabled|no|off)"
    r")",
    re.IGNORECASE,
)

_POSITIVE_PUBLIC_IP_PATTERN = re.compile(
    r"(?:"
    r"with\s+(?:a\s+)?public\s+ip"
    r"|assign\s+(?:a\s+)?public\s+ip"
    r"|enable\s+public\s+ip"
    r"|public[_\s]ip\s*[:=]\s*(?:true|enabled|yes|on)"
    r")",
    re.IGNORECASE,
)


def has_explicit_no_public_ip(prompt: str) -> bool:
    """Returns True when the user prompt explicitly forbids assigning a public IP."""
    return bool(_NO_PUBLIC_IP_PATTERN.search(prompt or ""))


def infer_os_preference(prompt: str, current_os: Optional[str] = None) -> str:
    """Infers or preserves the requested operating system from the user prompt."""
    prompt_lower = (prompt or "").lower()
    if "ubuntu" in prompt_lower:
        if "24.04" in prompt_lower or "noble" in prompt_lower:
            return "Ubuntu 24.04"
        if "20.04" in prompt_lower or "focal" in prompt_lower:
            return "Ubuntu 20.04"
        if current_os and current_os.lower().startswith("ubuntu"):
            return current_os
        return "Ubuntu 22.04"
    if "debian" in prompt_lower:
        if current_os and current_os.lower().startswith("debian"):
            return current_os
        return "Debian 12"
    if "amazon linux" in prompt_lower or "al2023" in prompt_lower:
        return "Amazon Linux 2023"
    return (current_os or "").strip() or "Amazon Linux 2023"


def extract_json_from_response(raw_text: str) -> Dict[str, Any]:
    """Robustly extracts JSON from an LLM response string."""
    clean = raw_text.strip()
    # Strip markdown code blocks if present
    if "```" in clean:
        match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", clean)
        if match:
            clean = match.group(1).strip()

    try:
        return json.loads(clean)
    except json.JSONDecodeError as e:
        # Fallback: find first '{' and last '}'
        start = clean.find("{")
        end = clean.rfind("}")
        if start != -1 and end != -1 and end > start:
            try:
                return json.loads(clean[start : end + 1])
            except Exception:
                pass
        raise AIParserError(f"AI response did not contain valid JSON: {e}\nRaw output: {raw_text[:200]}")


def test_groq_connectivity(
    api_key: Optional[str] = None,
    target_model: Optional[str] = None,
) -> Dict[str, Any]:
    """Tests connectivity to Groq API and validates availability of the target model.

    Returns structured status without exposing API keys or sensitive request headers:
    - api_key_configured: bool
    - connection_successful: bool
    - model_available: bool
    - configured_model: str
    - available_models: List[str]
    - last_successful_test: Optional[str]
    - error_message: Optional[str]
    """
    key = api_key if api_key is not None else config.groq_api_key
    model_name = target_model or config.groq_model

    result: Dict[str, Any] = {
        "api_key_configured": bool(key),
        "connection_successful": False,
        "model_available": False,
        "configured_model": model_name,
        "available_models": [],
        "last_successful_test": None,
        "error_message": None,
    }

    if not key:
        result["error_message"] = "Groq API key is not configured. Set GROQ_API_KEY in .env."
        return result

    try:
        from datetime import datetime, timezone
        from groq import Groq

        client = Groq(api_key=key, timeout=10.0)
        models_response = client.models.list()
        avail_models = [m.id for m in models_response.data] if models_response and models_response.data else []
        result["available_models"] = avail_models
        result["connection_successful"] = True
        result["model_available"] = model_name in avail_models

        now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        if result["model_available"]:
            result["last_successful_test"] = now_str
        else:
            result["error_message"] = (
                f"Model '{model_name}' was not found in available Groq models "
                f"({len(avail_models)} models retrieved). Please choose a supported model."
            )
        return result

    except Exception as e:
        err_str = str(e)
        if key in err_str:
            err_str = err_str.replace(key, "***REDACTED***")
        result["connection_successful"] = False
        result["model_available"] = False
        if "authentication" in err_str.lower() or "401" in err_str or "invalid_api_key" in err_str.lower():
            result["error_message"] = "Authentication failed: GROQ_API_KEY is invalid or expired."
        elif "connection" in err_str.lower() or "connect" in err_str.lower():
            result["error_message"] = "Network connection to Groq API failed. Check your internet connection."
        else:
            result["error_message"] = f"Groq API connection test failed: {err_str}"
        return result


class AIInfrastructureParser:
    """Interprets natural-language AWS requests into validated Pydantic models."""

    def __init__(self, provider: Optional[str] = None):
        self.provider = (provider or config.default_ai_provider).lower()

    def parse(self, user_request: str) -> InterpretedInfrastructure:
        """Parses natural-language user prompt into an InterpretedInfrastructure model."""
        clean_prompt = user_request.strip()
        if not clean_prompt:
            raise ValidationError("Empty infrastructure description provided.")

        # Dispatch to configured provider
        if self.provider == "groq":
            raw_response = self._call_groq(clean_prompt)
        elif self.provider in ("gemini", "google"):
            raw_response = self._call_gemini(clean_prompt)
        else:
            raise ConfigurationError(f"Unsupported AI provider '{self.provider}'. Use 'groq' or 'gemini'.")

        # Extract JSON
        parsed_dict = extract_json_from_response(raw_response)
        parsed_dict["user_request"] = clean_prompt

        # Validate with Pydantic
        try:
            interpreted = InterpretedInfrastructure.model_validate(parsed_dict)
        except Exception as e:
            raise ValidationError(f"Failed to validate interpreted infrastructure schema: {e}") from e

        # Normalization and sanity checks
        self._normalize_region(interpreted, clean_prompt)
        self._enforce_network_and_tag_rules(interpreted, clean_prompt)
        self._enforce_multi_service_rules(interpreted, clean_prompt)
        return interpreted

    def _normalize_region(self, model: InterpretedInfrastructure, prompt: str = "") -> None:
        """Normalizes region names (e.g. 'mumbai' -> 'ap-south-1') and prevents silent overrides."""
        prompt_lower = (prompt or model.user_request or "").lower()
        lowered = model.region.lower().strip()

        # 1. First priority: Check user prompt explicitly for known city/region aliases
        for alias, code in REGION_MAPPINGS.items():
            if re.search(r'\b' + re.escape(alias) + r'\b', prompt_lower):
                model.region = code
                model.assumptions = [a for a in model.assumptions if "region defaulted" not in a.lower()]
                return

        # 2. Check if model.region itself is a known alias
        if lowered in REGION_MAPPINGS:
            model.region = REGION_MAPPINGS[lowered]
            model.assumptions = [a for a in model.assumptions if "region defaulted" not in a.lower()]
            return

        # 3. Check for standard AWS region code in prompt (e.g. ap-south-1, us-west-2)
        aws_region_match = re.search(r'\b[a-z]{2}-[a-z]+-\d\b', prompt_lower)
        if aws_region_match:
            model.region = aws_region_match.group(0)
            model.assumptions = [a for a in model.assumptions if "region defaulted" not in a.lower()]
            return

        # 4. If neither prompt nor model provides a valid region:
        if not lowered or lowered in ("null", "none"):
            from services.region_service import get_selected_region
            model.region = get_selected_region()
            model.requires_clarification = True
            if "Target AWS region selection required" not in model.missing_information:
                model.missing_information.append("Target AWS region selection required")
            if not model.clarification_question:
                model.clarification_question = (
                    f"No target AWS region was specified. "
                    f"Defaulting to '{model.region}' (specify another if desired, e.g. 'ap-south-1', 'us-east-1')."
                )

    def _enforce_network_and_tag_rules(self, model: InterpretedInfrastructure, prompt: str) -> None:
        """Enforces deterministic business rules for existing VPC/subnet handling, private networking, and tags."""
        prompt_lower = prompt.lower()
        needs_clarification_reasons = []

        wants_existing_vpc = (
            "existing vpc" in prompt_lower
            or "my vpc" in prompt_lower
            or "own vpc" in prompt_lower
            or any(r.network.use_existing_vpc for r in model.resources)
        )

        wants_existing_subnet = (
            "existing subnet" in prompt_lower
            or "my subnet" in prompt_lower
            or "own subnet" in prompt_lower
            or any(r.network.use_existing_subnet for r in model.resources)
        )

        # 1. Deployment mode inference and clarification (applies only when EC2 resources exist)
        if model.resources:
            no_public_ip = has_explicit_no_public_ip(prompt_lower)
            has_explicit_public = bool(re.search(r'\b(public|internet-facing|external)\b', prompt_lower))
            has_explicit_private = bool(re.search(r'\b(private|internal|isolated)\b', prompt_lower))

            if has_explicit_public and not has_explicit_private:
                for r in model.resources:
                    r.network.deployment_mode = DeploymentMode.PUBLIC
                    if no_public_ip:
                        r.network.public_ip = False
                    elif _POSITIVE_PUBLIC_IP_PATTERN.search(prompt_lower):
                        r.network.public_ip = True
            elif has_explicit_private and not has_explicit_public:
                for r in model.resources:
                    r.network.deployment_mode = DeploymentMode.PRIVATE
                    r.network.public_ip = False
            elif has_explicit_public and has_explicit_private:
                model.requires_clarification = True
                if "Networking deployment mode selection required (PUBLIC or PRIVATE)" not in model.missing_information:
                    model.missing_information.append("Networking deployment mode selection required (PUBLIC or PRIVATE)")
                if not model.clarification_question:
                    model.clarification_question = (
                        "Your request mentioned both public and private networking. "
                        "Please clarify: should this EC2 instance be deployed in a PUBLIC subnet (internet-facing) or a PRIVATE subnet (internal/isolated)?"
                    )

            if no_public_ip:
                for r in model.resources:
                    r.network.public_ip = False

            # Preserve OS preference, IMDSv2, and detailed monitoring from prompt
            for r in model.resources:
                r.os_preference = infer_os_preference(prompt_lower, r.os_preference)
                if "imdsv2" in prompt_lower or "http_tokens" in prompt_lower:
                    r.require_imdsv2 = True
                if "detailed monitoring" in prompt_lower:
                    if (
                        "no detailed monitoring" in prompt_lower
                        or "disable detailed monitoring" in prompt_lower
                        or "without detailed monitoring" in prompt_lower
                    ):
                        r.detailed_monitoring = False
                    else:
                        r.detailed_monitoring = True

        for r in model.resources:
            if wants_existing_vpc:
                r.network.use_existing_vpc = True
                if not r.network.vpc_id:
                    if "Existing VPC ID or selection required" not in model.missing_information:
                        model.missing_information.append("Existing VPC ID or selection required")
                    needs_clarification_reasons.append("VPC")

            if wants_existing_subnet:
                r.network.use_existing_subnet = True
                if not r.network.subnet_id:
                    if "Existing Subnet ID or selection required" not in model.missing_information:
                        model.missing_information.append("Existing Subnet ID or selection required")
                    needs_clarification_reasons.append("subnet")

        # Strip invalid assumptions (such as using default VPC when existing was requested)
        if wants_existing_vpc:
            model.assumptions = [
                a for a in model.assumptions
                if "default vpc" not in a.lower()
            ]

        if wants_existing_subnet:
            model.assumptions = [
                a for a in model.assumptions
                if "auto-selected subnet" not in a.lower() and "default subnet" not in a.lower()
            ]

        # Clean arbitrary tags unless explicitly requested
        if "environment" not in prompt_lower and "tag" not in prompt_lower:
            for r in model.resources:
                r.tags = {}

        # Set clarification requirements if any required existing ID is missing
        if wants_existing_vpc or wants_existing_subnet:
            missing_vpc = any(not r.network.vpc_id for r in model.resources if r.network.use_existing_vpc)
            missing_subnet = any(not r.network.subnet_id for r in model.resources if r.network.use_existing_subnet)
            if missing_vpc or missing_subnet:
                model.requires_clarification = True
                items_needed = " and ".join(sorted(set(needs_clarification_reasons)))
                model.clarification_question = (
                    f"You requested using an existing {items_needed}. "
                    "Please provide the existing resource ID(s) (e.g. vpc-xxxx, subnet-xxxx) or select them."
                )

    def _enforce_multi_service_rules(self, model: InterpretedInfrastructure, prompt: str) -> None:
        """Validates multi-service specifications and enforces missing-input clarification without inventing IDs."""
        if not model.service_specs:
            return
        prompt_lower = prompt.lower()
        strip_tags = ("environment" not in prompt_lower and "tag" not in prompt_lower)
        for item in model.service_specs:
            cfg = item.config or {}
            if strip_tags and "tags" in cfg:
                cfg["tags"] = {}
            if item.service == AWSService.S3:
                bname = str(cfg.get("bucket_name") or "").strip()
                if "encrypted" not in cfg:
                    cfg["encrypted"] = True
                if "block_public_access" not in cfg:
                    cfg["block_public_access"] = True
                if "versioning" in prompt_lower and not any(
                    neg in prompt_lower for neg in ("no versioning", "without versioning", "disable versioning")
                ):
                    cfg["versioning"] = True
                if not bname:
                    model.requires_clarification = True
                    if "S3 bucket name required" not in model.missing_information:
                        model.missing_information.append("S3 bucket name required")
                    if not model.clarification_question:
                        model.clarification_question = (
                            "Please provide a globally unique S3 bucket name (3-63 lowercase letters, numbers, or hyphens), "
                            "or generate one on the next step."
                        )
            elif item.service == AWSService.LAMBDA:
                has_code = bool(
                    cfg.get("inline_code")
                    or cfg.get("zip_bytes_b64")
                    or cfg.get("image_uri")
                    or (cfg.get("s3_bucket") and cfg.get("s3_key"))
                )
                if not has_code:
                    model.requires_clarification = True
                    if "Lambda deployment code or container image required" not in model.missing_information:
                        model.missing_information.append("Lambda deployment code or container image required")
                    if not model.clarification_question:
                        model.clarification_question = (
                            "Please provide the Lambda deployment package (ZIP upload, S3 bucket/key, or inline handler code)."
                        )
            elif item.service == AWSService.SECURITY_GROUP:
                if not cfg.get("vpc_id") and not cfg.get("vpc_ref"):
                    ec2_vpc_id = next(
                        (r.network.vpc_id for r in model.resources if r.network.vpc_id),
                        None,
                    )
                    if ec2_vpc_id:
                        cfg["vpc_id"] = ec2_vpc_id
            elif item.service == AWSService.RDS:
                # Never persist any password fields in parsed specs
                for secret_key in ("password", "master_password", "master_user_password", "db_password"):
                    cfg.pop(secret_key, None)
                eng = str(cfg.get("engine") or "postgres").strip().lower()
                if eng in ("postgresql", "postgres"):
                    cfg["engine"] = "postgres"
                elif eng == "mysql":
                    cfg["engine"] = "mysql"
                if "storage_encrypted" not in cfg:
                    cfg["storage_encrypted"] = True
                if "storage_type" not in cfg:
                    cfg["storage_type"] = "gp3"
                if "backup_retention_period" not in cfg:
                    cfg["backup_retention_period"] = 7
                if "deletion_protection" not in cfg:
                    cfg["deletion_protection"] = True
                if "publicly_accessible" not in cfg:
                    cfg["publicly_accessible"] = False
                elif "publicly accessible" not in prompt_lower and "public" not in prompt_lower:
                    cfg["publicly_accessible"] = False
                if ("existing vpc" in prompt_lower or "my vpc" in prompt_lower) and not cfg.get("vpc_id") and not cfg.get("vpc_ref"):
                    model.requires_clarification = True
                    if "Existing VPC ID required for RDS" not in model.missing_information:
                        model.missing_information.append("Existing VPC ID required for RDS")
                    if not model.clarification_question:
                        model.clarification_question = (
                            "Please select the existing VPC and at least 2 private subnets across 2 Availability Zones for the RDS DB Subnet Group."
                        )
            elif item.service == AWSService.ECR:
                if "scan_on_push" not in cfg:
                    cfg["scan_on_push"] = True
                if "encrypted" not in cfg:
                    cfg["encrypted"] = True
                if not str(cfg.get("repository_name") or "").strip():
                    model.requires_clarification = True
                    if "ECR repository name required" not in model.missing_information:
                        model.missing_information.append("ECR repository name required")
            elif item.service == AWSService.ECS:
                if "assign_public_ip" not in cfg:
                    cfg["assign_public_ip"] = False
                if not cfg.get("image") and not cfg.get("ecr_ref"):
                    model.requires_clarification = True
                    if "Container image URI or ECR reference required for ECS" not in model.missing_information:
                        model.missing_information.append("Container image URI or ECR reference required for ECS")
                if ("existing vpc" in prompt_lower or "my vpc" in prompt_lower) and not cfg.get("subnet_ids") and not cfg.get("subnet_refs"):
                    model.requires_clarification = True
                    if "Existing VPC/Subnet selection required for ECS" not in model.missing_information:
                        model.missing_information.append("Existing VPC/Subnet selection required for ECS")
            elif item.service == AWSService.ALB:
                if "internal" in prompt_lower and "internet-facing" not in prompt_lower and "internet facing" not in prompt_lower:
                    cfg["scheme"] = "internal"
                for lst in cfg.get("listeners") or []:
                    if isinstance(lst, dict) and str(lst.get("protocol", "")).upper() == "HTTPS" and not lst.get("certificate_arn"):
                        model.requires_clarification = True
                        if "ACM certificate ARN required for HTTPS ALB listener" not in model.missing_information:
                            model.missing_information.append("ACM certificate ARN required for HTTPS ALB listener")
                if not cfg.get("subnet_ids") and not cfg.get("subnet_refs"):
                    model.requires_clarification = True
                    if "ALB requires at least 2 subnets across 2 Availability Zones" not in model.missing_information:
                        model.missing_information.append("ALB requires at least 2 subnets across 2 Availability Zones")

        # Link security_group service_specs to EC2 resources if EC2 has no explicit SG IDs
        sg_logical_ids = [
            item.logical_id for item in model.service_specs if item.service == AWSService.SECURITY_GROUP
        ]
        if sg_logical_ids and model.resources:
            for r in model.resources:
                if not r.network.security_group_ids:
                    r.network.security_group_ids = list(sg_logical_ids)


    def _call_groq(self, prompt: str) -> str:
        """Calls Groq API using groq client with configured model."""
        api_key = config.groq_api_key
        if not api_key:
            raise ConfigurationError(
                "Groq API key is not configured. Set the GROQ_API_KEY environment variable in .env."
            )

        model_name = config.groq_model
        try:
            from groq import Groq

            client = Groq(api_key=api_key, timeout=30.0)
            from services.region_service import get_selected_region
            default_reg = get_selected_region()
            completion = client.chat.completions.create(
                model=model_name,
                messages=[
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {
                        "role": "user",
                        "content": f"Default region is '{default_reg}'. Interpret this infrastructure request:\n\n{prompt}",
                    },
                ],
                temperature=0.1,
                max_tokens=1500,
                response_format={"type": "json_object"},
            )
            return completion.choices[0].message.content or "{}"
        except Exception as e:
            err_msg = str(e)
            if api_key in err_msg:
                err_msg = err_msg.replace(api_key, "***REDACTED***")
            if "model_not_found" in err_msg.lower() or "404" in err_msg:
                raise ConfigurationError(
                    f"Groq model '{model_name}' is not found or has been deprecated (HTTP 404). "
                    "Please check available models in Settings or update GROQ_MODEL in .env."
                ) from e
            if "authentication" in err_msg.lower() or "api_key" in err_msg.lower() or "401" in err_msg:
                raise ConfigurationError("Groq authentication failed: Check that GROQ_API_KEY is valid.") from e
            if "rate_limit" in err_msg.lower() or "429" in err_msg:
                raise AIParserError("Groq rate limit exceeded. Please wait a moment and try again.") from e
            raise AIParserError(f"Groq API request failed: {err_msg}") from e

    def _call_gemini(self, prompt: str) -> str:
        """Calls Google Gemini API using google-genai client."""
        api_key = config.gemini_api_key
        if not api_key:
            raise ConfigurationError(
                "Gemini API key is not configured. Set the GEMINI_API_KEY environment variable in .env."
            )

        try:
            from google import genai

            client = genai.Client(api_key=api_key)
            from services.region_service import get_selected_region
            default_reg = get_selected_region()
            full_prompt = (
                f"{SYSTEM_PROMPT}\n\n"
                f"Default region is '{default_reg}'.\n\n"
                f"User Request:\n{prompt}"
            )
            response = client.models.generate_content(
                model="gemini-2.5-flash",
                contents=full_prompt,
            )
            return response.text or "{}"
        except Exception as e:
            err_msg = str(e)
            if "authentication" in err_msg.lower() or "api_key" in err_msg.lower():
                raise ConfigurationError(f"Gemini authentication failed: Check that GEMINI_API_KEY is valid.") from e
            if "quota" in err_msg.lower() or "429" in err_msg:
                raise AIParserError("Gemini quota exceeded. Please wait a moment and retry.") from e
            raise AIParserError(f"Gemini API request failed: {e}") from e
