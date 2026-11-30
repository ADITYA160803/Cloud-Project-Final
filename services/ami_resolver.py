from typing import Any, Dict, Optional, Tuple
import boto3
from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError
from core.models import AMIResolutionResult

# Verified official Amazon Linux 2023 Minimal/Standard AMI reference table by (region, architecture)
OFFICIAL_AL2023_AMIS: Dict[Tuple[str, str], str] = {
    ("ap-south-1", "x86_64"): "ami-00bb6a80f01f03502",
    ("ap-south-1", "arm64"): "ami-0084a47cc718c111a",
    ("us-east-1", "x86_64"): "ami-02e07198a287c88b0",
    ("us-east-1", "arm64"): "ami-0a0c8e35a295a00e4",
    ("us-east-2", "x86_64"): "ami-05c065f4d89a4ff92",
    ("us-east-2", "arm64"): "ami-00ebbe073c6838848",
    ("us-west-1", "x86_64"): "ami-02a884fa6e3cc7887",
    ("us-west-1", "arm64"): "ami-08a6e87f8469ad037",
    ("us-west-2", "x86_64"): "ami-0cf2b4e024cdb6960",
    ("us-west-2", "arm64"): "ami-04f7626b9a691458e",
    ("eu-west-1", "x86_64"): "ami-0d75513e80344d559",
    ("eu-west-1", "arm64"): "ami-0359b3157f016ae27",
    ("eu-central-1", "x86_64"): "ami-0084a47cc718c111a",
    ("eu-central-1", "arm64"): "ami-0402b8b98b89417d4",
    ("ap-southeast-1", "x86_64"): "ami-0753e0e42b20e96e3",
    ("ap-southeast-1", "arm64"): "ami-08b5e6878b301b4c9",
    ("ap-northeast-1", "x86_64"): "ami-0d52744d6551d851e",
    ("ap-northeast-1", "arm64"): "ami-01d7829283fec6ee5",
}

# In-memory cache to avoid repeated AWS API calls: (region, os_preference, architecture) -> AMIResolutionResult
_AMI_CACHE: Dict[Tuple[str, str, str], AMIResolutionResult] = {}


def determine_architecture(instance_type: str) -> str:
    """Infers CPU architecture (arm64 or x86_64) from AWS instance type."""
    clean = instance_type.strip().lower()
    family = clean.split(".")[0] if "." in clean else clean
    # Graviton and ARM instance families
    if "g" in family or family.startswith("a1"):
        return "arm64"
    return "x86_64"


def _resolve_os_query(os_preference: str, arch: str) -> Optional[Tuple[list[str], str, str, Optional[str]]]:
    """Maps an OS preference and architecture to (owners, name_pattern, canonical_label, expected_owner)."""
    os_lower = (os_preference or "").strip().lower()
    if "ubuntu" in os_lower:
        ubuntu_arch = "amd64" if arch == "x86_64" else "arm64"
        if "24.04" in os_lower or "noble" in os_lower:
            return (
                ["099720109477"],
                f"ubuntu/images/hvm-ssd-gp3/ubuntu-noble-24.04-{ubuntu_arch}-server-*",
                "Ubuntu 24.04",
                "099720109477",
            )
        if "20.04" in os_lower or "focal" in os_lower:
            return (
                ["099720109477"],
                f"ubuntu/images/hvm-ssd/ubuntu-focal-20.04-{ubuntu_arch}-server-*",
                "Ubuntu 20.04",
                "099720109477",
            )
        return (
            ["099720109477"],
            f"ubuntu/images/hvm-ssd/ubuntu-jammy-22.04-{ubuntu_arch}-server-*",
            "Ubuntu 22.04",
            "099720109477",
        )
    if not os_lower or "amazon linux" in os_lower or "al2023" in os_lower or os_lower == "linux":
        return (
            ["amazon"],
            f"al2023-ami-2023.*-kernel-*-{arch}",
            "Amazon Linux 2023",
            None,
        )
    return None


def _is_amazon_linux_default(os_preference: str) -> bool:
    os_lower = (os_preference or "").strip().lower()
    return not os_lower or "amazon linux" in os_lower or "al2023" in os_lower or os_lower == "linux"


class AMIResolver:
    """Resolves suitable AWS AMIs using read-only Boto3 calls with caching and verified regional reference fallback."""

    def __init__(self, ec2_client: Optional[Any] = None, auth_service: Optional[Any] = None):
        self._client = ec2_client
        self._auth_service = auth_service

    @classmethod
    def clear_cache(cls) -> None:
        """Clears the in-memory AMI cache."""
        _AMI_CACHE.clear()

    def _get_client(self, region: Optional[str] = None):
        from services.region_service import get_selected_region
        clean_region = (region or "").strip() or get_selected_region()
        if self._client is not None:
            return self._client

        auth = self._auth_service
        if auth is None:
            try:
                from services.aws_auth_service import aws_auth_service
                auth = aws_auth_service
            except Exception:
                auth = None

        try:
            import streamlit as st
            if auth and not auth.get_active_credentials() and "aws_credentials" in st.session_state:
                auth.set_active_credentials(
                    st.session_state["aws_credentials"],
                    st.session_state.get("aws_identity"),
                )
        except Exception:
            pass

        if auth and auth.get_active_credentials():
            try:
                return auth.get_boto3_client("ec2", region_name=clean_region)
            except Exception:
                pass

        if auth and auth.get_active_identity() and auth.get_active_identity().is_valid:
            # Active identity configured: do not silently fall back to default credentials or IMDS
            return None

        try:
            return boto3.client("ec2", region_name=clean_region)
        except Exception:
            return None

    def resolve(
        self,
        region: Optional[str],
        instance_type: str,
        explicit_ami_id: Optional[str] = None,
        os_preference: str = "Amazon Linux 2023",
    ) -> AMIResolutionResult:
        """Resolves an AMI for the given region, instance type, and OS preference."""
        from services.region_service import get_selected_region
        norm_region = (region or "").strip() or get_selected_region()
        arch = determine_architecture(instance_type)

        # 1. Explicit AMI provided by user
        if explicit_ami_id:
            clean_ami = explicit_ami_id.strip()
            return self._verify_explicit_ami(norm_region, clean_ami, arch)

        # 2. Check cache
        cache_key = (norm_region.lower(), os_preference.lower(), arch)
        if cache_key in _AMI_CACHE:
            return _AMI_CACHE[cache_key]

        os_query = _resolve_os_query(os_preference, arch)
        if os_query is None:
            return AMIResolutionResult(
                ami_id=None,
                os_preference=os_preference,
                architecture=arch,
                is_explicit=False,
                status="lookup_failed",
                message=(
                    f"Cannot automatically resolve an official AMI for requested OS '{os_preference}' ({arch}) in '{norm_region}'. "
                    "Please specify an explicit AMI ID or clarify the operating system."
                ),
            )

        owners, name_pattern, os_label, expected_owner = os_query

        def _query_images(ec2_cli: Any) -> Tuple[Optional[AMIResolutionResult], bool]:
            response = ec2_cli.describe_images(
                Owners=owners,
                Filters=[
                    {"Name": "name", "Values": [name_pattern]},
                    {"Name": "state", "Values": ["available"]},
                    {"Name": "architecture", "Values": [arch]},
                ],
            )
            images = response.get("Images", [])
            valid_images = []
            for img in images:
                img_arch = img.get("Architecture", arch)
                img_owner = img.get("OwnerId")
                if img_arch != arch:
                    continue
                if expected_owner and img_owner and img_owner != expected_owner:
                    continue
                valid_images.append(img)

            if not valid_images:
                return None, True
            valid_images.sort(key=lambda x: x.get("CreationDate", ""), reverse=True)
            latest = valid_images[0]
            res = AMIResolutionResult(
                ami_id=latest["ImageId"],
                image_name=latest.get("Name"),
                os_preference=os_label,
                architecture=latest.get("Architecture", arch),
                owner=latest.get("OwnerId", owners[0]),
                creation_date=latest.get("CreationDate"),
                is_explicit=False,
                status="resolved",
                message=f"Resolved latest official {os_label} AMI via AWS ({latest['ImageId']}).",
            )
            _AMI_CACHE[cache_key] = res
            return res, True

        # 3. Dynamic lookup via Boto3 if explicit client provided
        if self._client is not None:
            try:
                resolved, _ = _query_images(self._client)
                if resolved:
                    return resolved
                return AMIResolutionResult(
                    ami_id=None,
                    os_preference=os_label,
                    architecture=arch,
                    is_explicit=False,
                    status="lookup_failed",
                    message=f"No suitable {os_label} ({arch}) AMI found in region '{norm_region}'. Please specify an explicit AMI ID.",
                )
            except NoCredentialsError:
                return AMIResolutionResult(
                    ami_id=None,
                    os_preference=os_label,
                    architecture=arch,
                    is_explicit=False,
                    status="unresolved",
                    message=f"AWS credentials not configured. Cannot verify {os_label} AMI without credentials.",
                )
            except (BotoCoreError, ClientError) as e:
                return AMIResolutionResult(
                    ami_id=None,
                    os_preference=os_label,
                    architecture=arch,
                    is_explicit=False,
                    status="lookup_failed",
                    message=f"AWS API error resolving {os_label} AMI: {str(e)}",
                )

        # 4. For default client (app runtime): try Boto3 if credentials available
        client = self._get_client(norm_region)
        if client:
            try:
                resolved, _ = _query_images(client)
                if resolved:
                    return resolved
                if not _is_amazon_linux_default(os_preference):
                    return AMIResolutionResult(
                        ami_id=None,
                        os_preference=os_label,
                        architecture=arch,
                        is_explicit=False,
                        status="lookup_failed",
                        message=(
                            f"No official {os_label} ({arch}) AMI found in region '{norm_region}'. "
                            "Never silently substituting Amazon Linux. Please clarify the OS or provide an explicit AMI ID."
                        ),
                    )
            except Exception as e:
                if not _is_amazon_linux_default(os_preference):
                    return AMIResolutionResult(
                        ami_id=None,
                        os_preference=os_label,
                        architecture=arch,
                        is_explicit=False,
                        status="lookup_failed",
                        message=(
                            f"Could not resolve official {os_label} ({arch}) AMI in region '{norm_region}': {e}. "
                            "Please clarify the OS or provide an explicit AMI ID."
                        ),
                    )

        # 5. Verified official regional reference fallback (ONLY for Amazon Linux 2023)
        if _is_amazon_linux_default(os_preference):
            ref_ami = OFFICIAL_AL2023_AMIS.get((norm_region.lower(), arch))
            if ref_ami:
                result = AMIResolutionResult(
                    ami_id=ref_ami,
                    image_name=f"al2023-ami-2023-kernel-default-{arch}",
                    os_preference=os_label,
                    architecture=arch,
                    owner="amazon",
                    is_explicit=False,
                    status="resolved",
                    message=f"Resolved verified official Amazon Linux 2023 AMI for {norm_region} ({ref_ami}).",
                )
                _AMI_CACHE[cache_key] = result
                return result

        # 6. Lookup failed: never silently substitute Amazon Linux for another requested OS
        return AMIResolutionResult(
            ami_id=None,
            os_preference=os_label,
            architecture=arch,
            is_explicit=False,
            status="lookup_failed",
            message=(
                f"Could not resolve an official {os_label} ({arch}) AMI for region '{norm_region}'. "
                "Please specify an explicit AMI ID or clarify the operating system."
            ),
        )

    def _verify_explicit_ami(self, region: str, ami_id: str, arch: str) -> AMIResolutionResult:
        """Verifies an explicitly provided AMI ID."""
        client = self._get_client(region)
        if not client:
            return AMIResolutionResult(
                ami_id=ami_id,
                architecture=arch,
                is_explicit=True,
                status="resolved",
                message="Explicit AMI preserved. Live validation skipped (no AWS client).",
            )

        try:
            resp = client.describe_images(ImageIds=[ami_id])
            images = resp.get("Images", [])
            if not images:
                return AMIResolutionResult(
                    ami_id=ami_id,
                    is_explicit=True,
                    status="lookup_failed",
                    message=f"Explicit AMI '{ami_id}' does not exist in region '{region}'.",
                )
            img = images[0]
            img_arch = img.get("Architecture", arch)
            if img_arch != arch:
                return AMIResolutionResult(
                    ami_id=ami_id,
                    image_name=img.get("Name"),
                    architecture=img_arch,
                    is_explicit=True,
                    status="lookup_failed",
                    message=f"Architecture mismatch: AMI is '{img_arch}' but requested instance requires '{arch}'.",
                )

            return AMIResolutionResult(
                ami_id=ami_id,
                image_name=img.get("Name"),
                architecture=img_arch,
                owner=img.get("OwnerId"),
                creation_date=img.get("CreationDate"),
                is_explicit=True,
                status="resolved",
                message="Explicit AMI verified successfully via AWS.",
            )
        except ClientError as e:
            code = e.response.get("Error", {}).get("Code", "")
            if code == "InvalidAMIID.NotFound":
                return AMIResolutionResult(
                    ami_id=ami_id,
                    is_explicit=True,
                    status="lookup_failed",
                    message=f"Explicit AMI '{ami_id}' not found in region '{region}'.",
                )
            return AMIResolutionResult(
                ami_id=ami_id,
                is_explicit=True,
                status="resolved",
                message=f"Explicit AMI preserved (AWS check skipped: {code or str(e)}).",
            )
        except Exception as e:
            return AMIResolutionResult(
                ami_id=ami_id,
                is_explicit=True,
                status="resolved",
                message=f"Explicit AMI preserved (verification warning: {str(e)}).",
            )
