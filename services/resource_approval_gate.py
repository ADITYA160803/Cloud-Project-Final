from typing import Any, Dict, Optional

from core.exceptions import ResourceApprovalPendingError, ResourceApprovalRejectedError
from database.repository import DeploymentRepository


class ResourceApprovalGate:
    """SQLite-backed per-resource operator approval gate with idempotent resume support."""

    def __init__(self, repository: DeploymentRepository, deployment_id: str):
        self.repo = repository
        self.deployment_id = deployment_id

    def check_or_pause(
        self,
        step_key: str,
        step_index: int,
        stage: str,
        operation: str,
        resource_type: str,
        resource_name: str,
        region: str,
        configuration: Dict[str, Any],
        explanation: str,
    ) -> Optional[str]:
        """Checks checkpoint state before an AWS create API call.

        Returns:
            Existing AWS resource ID if this step was already created (caller must skip re-creation),
            or None if approved and ready to execute this single create API call.

        Raises:
            ResourceApprovalPendingError: When awaiting explicit operator approval.
            ResourceApprovalRejectedError: When explicitly rejected by the operator.
        """
        cp = self.repo.upsert_resource_checkpoint(
            deployment_id=self.deployment_id,
            step_key=step_key,
            step_index=step_index,
            stage=stage,
            operation=operation,
            resource_type=resource_type,
            resource_name=resource_name,
            region=region,
            configuration=configuration,
            explanation=explanation,
        )
        if cp.get("execution_status") == "created" and cp.get("aws_resource_id"):
            return str(cp["aws_resource_id"])

        appr = (cp.get("approval_status") or "pending").lower()
        if appr == "rejected":
            raise ResourceApprovalRejectedError(cp)
        if appr != "approved":
            raise ResourceApprovalPendingError(cp)
        return None

    def mark_created(self, step_key: str, aws_resource_id: str) -> None:
        self.repo.mark_resource_checkpoint_created(self.deployment_id, step_key, aws_resource_id)

    def mark_failed(self, step_key: str, error_message: str) -> None:
        self.repo.mark_resource_checkpoint_failed(self.deployment_id, step_key, error_message)
