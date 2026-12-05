
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import sys
import time

from dataclasses import dataclass
from typing import Any, Optional

from google.api_core.exceptions import (
    Conflict,
    GoogleAPICallError,
    NotFound,
)
from google.cloud import compute_v1


# ============================================================
# CONFIGURATION
# ============================================================

PROJECT_ID = os.getenv("GOOGLE_CLOUD_PROJECT", "").strip()
DEFAULT_ZONE = os.getenv(
    "GOOGLE_CLOUD_ZONE",
    "europe-west1-b",
).strip()

MACHINE_TYPE = os.getenv(
    "GCP_WINDOWS_MACHINE_TYPE",
    "e2-standard-4",
).strip()

BOOT_DISK_GB = int(
    os.getenv("GCP_WINDOWS_BOOT_DISK_GB", "100")
)

WINDOWS_IMAGE_PROJECT = os.getenv(
    "GCP_WINDOWS_IMAGE_PROJECT",
    "windows-cloud",
).strip()

WINDOWS_IMAGE_FAMILY = os.getenv(
    "GCP_WINDOWS_IMAGE_FAMILY",
    "windows-2022",
).strip()

NETWORK_NAME = os.getenv(
    "GCP_NETWORK",
    "default",
).strip()

SUBNETWORK = os.getenv(
    "GCP_SUBNETWORK",
    "",
).strip()

ALLOW_EXTERNAL_IP = (
    os.getenv(
        "GCP_ALLOW_EXTERNAL_IP",
        "false",
    ).strip().lower() == "true"
)

GUEST_AGENT_URL = os.getenv(
    "GOLD_SCALPER_GUEST_AGENT_URL",
    "",
).strip()

GUEST_AGENT_VERSION = os.getenv(
    "GOLD_SCALPER_GUEST_AGENT_VERSION",
    "1",
).strip()

OPERATION_TIMEOUT_SECONDS = int(
    os.getenv("GCP_OPERATION_TIMEOUT", "600")
)

POLL_INTERVAL_SECONDS = 3

INSTANCE_PREFIX = "gold-scalper"
MANAGED_LABEL_VALUE = "gold-scalper-ai"

ACCOUNT_ID_PATTERN = re.compile(
    r"^[A-Za-z0-9_-]{1,50}$"
)

ZONE_PATTERN = re.compile(
    r"^[a-z]+-[a-z0-9]+-[a-z0-9]+$"
)

PLATFORM_VALUES = {"MT4", "MT5"}


# ============================================================
# LOGGING
# ============================================================

logging.basicConfig(
    level=os.getenv(
        "LOG_LEVEL",
        "INFO",
    ).upper(),
    format=(
        "%(asctime)s %(levelname)s "
        "[GoldScalperExecutionWorker] %(message)s"
    ),
    handlers=[logging.StreamHandler(sys.stdout)],
)

logger = logging.getLogger(
    "gold_scalper.execution_worker"
)


# ============================================================
# EXCEPTIONS
# ============================================================

class CloudExecutionError(Exception):
    pass


class CloudConfigurationError(CloudExecutionError):
    pass


class CloudInstanceNotFound(CloudExecutionError):
    pass


class CloudInstanceConflict(CloudExecutionError):
    pass


class CloudOperationTimeout(CloudExecutionError):
    pass


class CloudOwnershipError(CloudExecutionError):
    pass


# ============================================================
# MACHINE CONFIGURATION
# ============================================================

@dataclass(frozen=True)
class ExecutionMachineConfig:
    account_id: str
    platform: str
    zone: str = DEFAULT_ZONE
    machine_type: str = MACHINE_TYPE
    boot_disk_gb: int = BOOT_DISK_GB

    def __post_init__(self) -> None:
        account_id = str(self.account_id).strip()
        platform = str(self.platform).strip().upper()
        zone = str(self.zone).strip()
        machine_type = str(self.machine_type).strip()

        if not ACCOUNT_ID_PATTERN.fullmatch(account_id):
            raise ValueError("Invalid account ID.")

        if platform not in PLATFORM_VALUES:
            raise ValueError("Platform must be MT4 or MT5.")

        if not ZONE_PATTERN.fullmatch(zone):
            raise ValueError("Invalid Google Cloud zone.")

        if not machine_type:
            raise ValueError("Machine type is required.")

        try:
            disk_size = int(self.boot_disk_gb)
        except (TypeError, ValueError):
            raise ValueError("Invalid boot disk size.")

        if disk_size < 50:
            raise ValueError(
                "Windows boot disk must be at least 50 GB."
            )

        object.__setattr__(
            self,
            "account_id",
            account_id,
        )

        object.__setattr__(
            self,
            "platform",
            platform,
        )

        object.__setattr__(
            self,
            "zone",
            zone,
        )

        object.__setattr__(
            self,
            "machine_type",
            machine_type,
        )

        object.__setattr__(
            self,
            "boot_disk_gb",
            disk_size,
        )


# ============================================================
# GOOGLE CLOUD EXECUTION MANAGER
# ============================================================

class GoogleCloudExecutionManager:
    """
    Manages dedicated Google Cloud Windows VMs.

    This module handles infrastructure only.

    It does not:
      - Receive broker passwords.
      - Log in to MT4 or MT5.
      - Install or attach the Gold Scalper EA.
      - Generate trading signals.
      - Authorize or execute trades.
      - Change the original MQL5 entry strategy.
    """

    def __init__(self) -> None:

        if not PROJECT_ID:
            raise CloudConfigurationError(
                "GOOGLE_CLOUD_PROJECT is required."
            )

        if not DEFAULT_ZONE or not ZONE_PATTERN.fullmatch(
            DEFAULT_ZONE
        ):
            raise CloudConfigurationError(
                "GOOGLE_CLOUD_ZONE is invalid."
            )

        if not NETWORK_NAME:
            raise CloudConfigurationError(
                "GCP_NETWORK is required."
            )

        if BOOT_DISK_GB < 50:
            raise CloudConfigurationError(
                "GCP_WINDOWS_BOOT_DISK_GB must be at least 50."
            )

        if OPERATION_TIMEOUT_SECONDS <= 0:
            raise CloudConfigurationError(
                "GCP_OPERATION_TIMEOUT must be positive."
            )

        if not MACHINE_TYPE:
            raise CloudConfigurationError(
                "GCP_WINDOWS_MACHINE_TYPE is required."
            )

        if GUEST_AGENT_URL:
            if not GUEST_AGENT_URL.startswith("https://"):
                raise CloudConfigurationError(
                    "Guest agent URL must use HTTPS."
                )

        self.project = PROJECT_ID

        self.instances = compute_v1.InstancesClient()

        self.operation_client = (
            compute_v1.ZoneOperationsClient()
        )

        logger.info(
            "Google Cloud manager initialized."
        )

        logger.info(
            "Project: %s",
            self.project,
        )

        logger.info(
            "Default zone: %s",
            DEFAULT_ZONE,
        )

    # ========================================================
    # VALIDATION
    # ========================================================

    @staticmethod
    def normalize_account_id(
        account_id: str,
    ) -> str:

        value = str(account_id).strip()

        if not ACCOUNT_ID_PATTERN.fullmatch(value):
            raise ValueError("Invalid account ID.")

        return value

    @staticmethod
    def validate_zone(zone: str) -> str:

        value = str(zone).strip()

        if not ZONE_PATTERN.fullmatch(value):
            raise ValueError("Invalid Google Cloud zone.")

        return value

    @staticmethod
    def region_from_zone(zone: str) -> str:

        zone = GoogleCloudExecutionManager.validate_zone(
            zone
        )

        return zone.rsplit("-", 1)[0]

    # ========================================================
    # INSTANCE NAMING
    # ========================================================

    @classmethod
    def instance_name(
        cls,
        account_id: str,
    ) -> str:

        account_id = cls.normalize_account_id(
            account_id
        )

        safe_id = re.sub(
            r"[^a-z0-9-]",
            "-",
            account_id.lower(),
        ).strip("-")

        digest = hashlib.sha256(
            account_id.encode("utf-8")
        ).hexdigest()[:10]

        name = (
            f"{INSTANCE_PREFIX}-"
            f"{safe_id}-"
            f"{digest}"
        )

        return name[:63].rstrip("-")

    # ========================================================
    # INSTANCE LABELS
    # ========================================================

    @classmethod
    def instance_labels(
        cls,
        config: ExecutionMachineConfig,
    ) -> dict[str, str]:

        account_hash = hashlib.sha256(
            config.account_id.encode("utf-8")
        ).hexdigest()[:16]

        return {
            "managed-by": MANAGED_LABEL_VALUE,
            "account-hash": account_hash,
            "platform": config.platform.lower(),
            "application": "gold-scalper",
        }

    # ========================================================
    # POWERSHELL ESCAPING
    # ========================================================

    @staticmethod
    def powershell_literal(value: str) -> str:

        return (
            "'"
            + str(value).replace("'", "''")
            + "'"
        )

    # ========================================================
    # WINDOWS STARTUP SCRIPT
    # ========================================================

    def startup_script(
        self,
        config: ExecutionMachineConfig,
    ) -> str:

        platform = self.powershell_literal(
            config.platform
        )

        account_id = self.powershell_literal(
            config.account_id
        )

        agent_url = self.powershell_literal(
            GUEST_AGENT_URL
        )

        agent_version = self.powershell_literal(
            GUEST_AGENT_VERSION
        )

        return f"""
$ErrorActionPreference = "Stop"

$Root = "C:\\GoldScalper"
$Logs = Join-Path $Root "logs"

New-Item -ItemType Directory -Force -Path $Root | Out-Null
New-Item -ItemType Directory -Force -Path $Logs | Out-Null

$LogFile = Join-Path $Logs "bootstrap.log"

function Write-Log {{
    param([string]$Message)

    Add-Content -Path $LogFile -Value (
        "$(Get-Date -Format o) $Message"
    )
}}

$Platform = {platform}
$AccountId = {account_id}
$AgentUrl = {agent_url}
$AgentVersion = {agent_version}

Write-Log "Gold Scalper Windows bootstrap started."
Write-Log "Platform: $Platform"
Write-Log "Guest agent version: $AgentVersion"

$NetworkReady = $false

for ($i = 0; $i -lt 60; $i++) {{
    try {{
        $Response = Invoke-WebRequest `
            -Uri "https://www.google.com" `
            -UseBasicParsing `
            -TimeoutSec 5

        if ($Response.StatusCode -ge 200) {{
            $NetworkReady = $true
            break
        }}
    }}
    catch {{
        Start-Sleep -Seconds 5
    }}
}}

if (-not $NetworkReady) {{
    Write-Log "Outbound network unavailable."
    exit 1
}}

Write-Log "Outbound networking available."

if ([string]::IsNullOrWhiteSpace($AgentUrl)) {{
    Write-Log "Guest agent URL is not configured."
    Write-Log "No guest agent was installed."
    exit 0
}}

if (-not $AgentUrl.StartsWith("https://")) {{
    Write-Log "Guest agent URL must use HTTPS."
    exit 1
}}

$Installer = Join-Path $Root "guest-agent-installer.exe"

try {{
    Write-Log "Downloading guest agent installer."

    Invoke-WebRequest `
        -Uri $AgentUrl `
        -OutFile $Installer `
        -UseBasicParsing `
        -TimeoutSec 120

    $Signature = Get-AuthenticodeSignature $Installer

    if ($Signature.Status -ne "Valid") {{
        throw "Installer signature validation failed."
    }}

    Write-Log "Installer signature verified."
    Write-Log "Installer execution is not enabled."
}}
catch {{
    Write-Log "Guest agent download or verification failed."
    Write-Log $_.Exception.Message
    exit 1
}}

Write-Log "Windows bootstrap completed."
"""

    # ========================================================
    # BOOT DISK
    # ========================================================

    def create_boot_disk(
        self,
        config: ExecutionMachineConfig,
    ) -> compute_v1.AttachedDisk:

        disk = compute_v1.AttachedDisk()

        disk.boot = True
        disk.auto_delete = True
        disk.type_ = "PERSISTENT"

        initialize = (
            compute_v1.AttachedDiskInitializeParams()
        )

        initialize.disk_size_gb = (
            config.boot_disk_gb
        )

        initialize.disk_type = (
            f"zones/{config.zone}/diskTypes/pd-balanced"
        )

        initialize.source_image = (
            f"projects/{WINDOWS_IMAGE_PROJECT}"
            f"/global/images/family/{WINDOWS_IMAGE_FAMILY}"
        )

        disk.initialize_params = initialize

        return disk

    # ========================================================
    # NETWORK INTERFACE
    # ========================================================

    def create_network_interface(
        self,
        zone: str,
    ) -> compute_v1.NetworkInterface:

        zone = self.validate_zone(zone)

        interface = compute_v1.NetworkInterface()

        interface.name = "nic0"

        interface.network = (
            f"global/networks/{NETWORK_NAME}"
        )

        if SUBNETWORK:

            region = self.region_from_zone(zone)

            interface.subnetwork = (
                f"regions/{region}/subnetworks/{SUBNETWORK}"
            )

        # External IP is disabled by default.
        # Use Cloud NAT for outbound internet access
        # when no public IP is required.

        if ALLOW_EXTERNAL_IP:

            access = compute_v1.AccessConfig()

            access.name = "external-nat"
            access.type_ = "ONE_TO_ONE_NAT"

            interface.access_configs = [access]

        return interface

    # ========================================================
    # BUILD INSTANCE
    # ========================================================

    def build_instance(
        self,
        config: ExecutionMachineConfig,
    ) -> compute_v1.Instance:

        instance = compute_v1.Instance()

        instance.name = self.instance_name(
            config.account_id
        )

        instance.machine_type = (
            f"zones/{config.zone}/machineTypes/"
            f"{config.machine_type}"
        )

        instance.labels = self.instance_labels(
            config
        )

        instance.disks = [
            self.create_boot_disk(config)
        ]

        instance.network_interfaces = [
            self.create_network_interface(
                config.zone
            )
        ]

        metadata = compute_v1.Metadata()

        metadata.items = [
            compute_v1.Items(
                key="windows-startup-script-ps1",
                value=self.startup_script(config),
            ),
            compute_v1.Items(
                key="gold-scalper-platform",
                value=config.platform,
            ),
            compute_v1.Items(
                key="gold-scalper-guest-agent-version",
                value=GUEST_AGENT_VERSION,
            ),
        ]

        instance.metadata = metadata

        instance.tags = compute_v1.Tags(
            items=["gold-scalper-execution"]
        )

        return instance

    # ========================================================
    # WAIT FOR GOOGLE CLOUD OPERATION
    # ========================================================

    def wait_for_operation(
        self,
        operation_name: str,
        zone: str,
    ) -> None:

        zone = self.validate_zone(zone)

        deadline = (
            time.monotonic()
            + OPERATION_TIMEOUT_SECONDS
        )

        while time.monotonic() < deadline:

            operation = self.operation_client.get(
                project=self.project,
                zone=zone,
                operation=operation_name,
            )

            if (
                operation.status
                == compute_v1.Operation.Status.DONE
            ):

                if operation.error:

                    errors = [
                        getattr(
                            item,
                            "message",
                            "Unknown operation error",
                        )
                        for item in operation.error.errors
                    ]

                    raise CloudExecutionError(
                        "Google Cloud operation failed: "
                        + "; ".join(errors)
                    )

                return

            time.sleep(POLL_INTERVAL_SECONDS)

        raise CloudOperationTimeout(
            f"Operation timed out: {operation_name}"
        )

    # ========================================================
    # GET INSTANCE
    # ========================================================

    def get_instance(
        self,
        name: str,
        zone: str,
        allow_missing: bool = False,
    ) -> Optional[compute_v1.Instance]:

        zone = self.validate_zone(zone)

        try:

            return self.instances.get(
                project=self.project,
                zone=zone,
                instance=name,
            )

        except NotFound:

            if allow_missing:
                return None

            raise CloudInstanceNotFound(
                f"Machine not found: {name}"
            )

    # ========================================================
    # OWNERSHIP CHECK
    # ========================================================

    @staticmethod
    def verify_managed_instance(
        instance: compute_v1.Instance,
    ) -> None:

        labels = instance.labels or {}

        if (
            labels.get("managed-by")
            != MANAGED_LABEL_VALUE
        ):

            raise CloudOwnershipError(
                "Refusing to operate on an unmanaged VM."
            )

    # ========================================================
    # PROVISION ACCOUNT VM
    # ========================================================

    def provision_account(
        self,
        config: ExecutionMachineConfig,
    ) -> dict[str, Any]:

        name = self.instance_name(
            config.account_id
        )

        existing = self.get_instance(
            name,
            config.zone,
            allow_missing=True,
        )

        if existing is not None:

            self.verify_managed_instance(
                existing
            )

            expected_labels = self.instance_labels(
                config
            )

            actual_labels = existing.labels or {}

            if (
                actual_labels.get("account-hash")
                != expected_labels["account-hash"]
            ):

                raise CloudOwnershipError(
                    "Existing VM account identity does not match."
                )

            raise CloudInstanceConflict(
                "A managed VM already exists for this account."
            )

        instance = self.build_instance(config)

        logger.info(
            "Provisioning %s for account hash %s",
            name,
            self.instance_labels(config)["account-hash"],
        )

        try:

            operation = self.instances.insert(
                project=self.project,
                zone=config.zone,
                instance_resource=instance,
            )

            self.wait_for_operation(
                operation.name,
                config.zone,
            )

        except Conflict as exc:

            raise CloudInstanceConflict(
                "Google Cloud reports an instance conflict."
            ) from exc

        except GoogleAPICallError as exc:

            logger.exception(
                "Google Cloud provisioning failed."
            )

            raise CloudExecutionError(
                "Google Cloud provisioning failed."
            ) from exc

        created = self.get_instance(
            name,
            config.zone,
        )

        if created is None:

            raise CloudExecutionError(
                "VM creation completed but VM could not be retrieved."
            )

        self.verify_managed_instance(created)

        logger.info(
            "Managed VM created: %s",
            name,
        )

        return self.serialize_instance(created)

    # ========================================================
    # ACCOUNT VM STATUS
    # ========================================================

    def get_status(
        self,
        account_id: str,
        zone: str = DEFAULT_ZONE,
    ) -> dict[str, Any]:

        name = self.instance_name(account_id)

        instance = self.get_instance(
            name,
            zone,
        )

        if instance is None:
            raise CloudInstanceNotFound(name)

        self.verify_managed_instance(instance)

        expected_hash = hashlib.sha256(
            self.normalize_account_id(
                account_id
            ).encode("utf-8")
        ).hexdigest()[:16]

        if (
            (instance.labels or {}).get("account-hash")
            != expected_hash
        ):

            raise CloudOwnershipError(
                "VM account identity does not match."
            )

        return self.serialize_instance(instance)

    # ========================================================
    # LIST MANAGED VMS
    # ========================================================

    def list_instances(
        self,
        zone: str = DEFAULT_ZONE,
    ) -> list[dict[str, Any]]:

        zone = self.validate_zone(zone)

        request = compute_v1.ListInstancesRequest(
            project=self.project,
            zone=zone,
            filter=(
                'labels.managed-by="'
                f'{MANAGED_LABEL_VALUE}"'
            ),
        )

        results = self.instances.list(
            request=request
        )

        return [
            self.serialize_instance(instance)
            for instance in results
            if (
                (instance.labels or {}).get("managed-by")
                == MANAGED_LABEL_VALUE
            )
        ]

    # ========================================================
    # DELETE ACCOUNT VM
    # ========================================================

    def delete_account_machine(
        self,
        account_id: str,
        zone: str = DEFAULT_ZONE,
        confirm: bool = False,
    ) -> dict[str, Any]:

        if confirm is not True:

            raise CloudExecutionError(
                "Explicit deletion confirmation is required."
            )

        account_id = self.normalize_account_id(
            account_id
        )

        zone = self.validate_zone(zone)

        name = self.instance_name(account_id)

        instance = self.get_instance(
            name,
            zone,
            allow_missing=True,
        )

        if instance is None:

            return {
                "success": True,
                "removed": False,
                "instance": name,
            }

        self.verify_managed_instance(instance)

        expected_hash = hashlib.sha256(
            account_id.encode("utf-8")
        ).hexdigest()[:16]

        labels = instance.labels or {}

        if labels.get("account-hash") != expected_hash:

            raise CloudOwnershipError(
                "VM account identity does not match."
            )

        try:

            operation = self.instances.delete(
                project=self.project,
                zone=zone,
                instance=name,
            )

            self.wait_for_operation(
                operation.name,
                zone,
            )

        except NotFound:

            return {
                "success": True,
                "removed": False,
                "instance": name,
            }

        except GoogleAPICallError as exc:

            logger.exception(
                "VM deletion failed."
            )

            raise CloudExecutionError(
                "Google Cloud VM deletion failed."
            ) from exc

        logger.info(
            "Managed VM deleted: %s",
            name,
        )

        return {
            "success": True,
            "removed": True,
            "instance": name,
        }

    # ========================================================
    # SERIALIZE INSTANCE
    # ========================================================

    @staticmethod
    def serialize_instance(
        instance: compute_v1.Instance,
    ) -> dict[str, Any]:

        external_ip = None
        internal_ip = None

        for interface in (
            instance.network_interfaces or []
        ):

            internal_ip = interface.network_i_p

            for access in (
                interface.access_configs or []
            ):

                if access.nat_i_p:
                    external_ip = access.nat_i_p

        labels = instance.labels or {}

        zone = (
            instance.zone.split("/")[-1]
            if instance.zone
            else None
        )

        machine_type = (
            instance.machine_type.split("/")[-1]
            if instance.machine_type
            else None
        )

        return {
            "name": instance.name,
            "status": instance.status,
            "zone": zone,
            "machine_type": machine_type,
            "platform": labels.get("platform"),
            "account_hash": labels.get("account-hash"),
            "internal_ip": internal_ip,
            "external_ip": external_ip,
            "managed": (
                labels.get("managed-by")
                == MANAGED_LABEL_VALUE
            ),
        }


# ============================================================
# COMMAND LINE
# ============================================================

def main() -> int:

    parser = argparse.ArgumentParser(
        description=(
            "Gold Scalper AI Google Cloud VM manager"
        )
    )

    subparsers = parser.add_subparsers(
        dest="action",
        required=True,
    )

    create_parser = subparsers.add_parser("create")

    create_parser.add_argument(
        "--account-id",
        required=True,
    )

    create_parser.add_argument(
        "--platform",
        choices=["MT4", "MT5"],
        required=True,
    )

    status_parser = subparsers.add_parser("status")

    status_parser.add_argument(
        "--account-id",
        required=True,
    )

    delete_parser = subparsers.add_parser("delete")

    delete_parser.add_argument(
        "--account-id",
        required=True,
    )

    delete_parser.add_argument(
        "--confirm",
        action="store_true",
    )

    list_parser = subparsers.add_parser("list")

    list_parser.add_argument(
        "--zone",
        default=DEFAULT_ZONE,
    )

    args = parser.parse_args()

    try:

        manager = GoogleCloudExecutionManager()

        if args.action == "create":

            config = ExecutionMachineConfig(
                account_id=args.account_id,
                platform=args.platform,
            )

            result = manager.provision_account(
                config
            )

        elif args.action == "status":

            result = manager.get_status(
                args.account_id
            )

        elif args.action == "delete":

            result = manager.delete_account_machine(
                account_id=args.account_id,
                confirm=args.confirm,
            )

        elif args.action == "list":

            result = manager.list_instances(
                zone=args.zone
            )

        else:

            parser.error("Unknown action.")
            return 2

        print(
            json.dumps(
                result,
                indent=2,
                ensure_ascii=False,
            )
        )

        return 0

    except (
        CloudExecutionError,
        GoogleAPICallError,
        ValueError,
    ) as exc:

        logger.error(
            "Cloud operation failed: %s",
            str(exc),
        )

        return 1

    except Exception:

        logger.exception(
            "Unexpected execution worker error."
        )

        return 1


if __name__ == "__main__":
    raise SystemExit(main())
