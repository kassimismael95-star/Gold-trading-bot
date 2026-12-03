
"""
GOLD SCALPER AI
File: services/cloud-execution/worker.py

Google Cloud execution infrastructure manager.

One dedicated Windows VM per customer trading account.

Responsibilities:
    - Provision Windows Server machines on Google Cloud.
    - Isolate machines using account-specific names and labels.
    - Support MT4 and MT5 account environments.
    - Check VM status.
    - List managed execution machines.
    - Safely delete managed machines.

Security:
    - Never puts broker passwords in VM metadata.
    - Never logs API secrets or broker credentials.
    - Uses Google Application Default Credentials.
    - Does not expose RDP to the public internet.

IMPORTANT:
    This is the cloud infrastructure provisioner.
    It does not yet install or operate MT4/MT5.
    A separate Windows guest agent will do that.

Required packages:
    pip install google-cloud-compute

Authentication:
    Configure Google Cloud Application Default Credentials,
    or attach a service account to the machine running this service.
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import sys
import time

from dataclasses import dataclass
from typing import Optional

from google.api_core.exceptions import (
    GoogleAPICallError,
    NotFound,
    Conflict,
)

from google.cloud import compute_v1


# ============================================================
# CONFIGURATION
# ============================================================

PROJECT_ID = os.getenv("GOOGLE_CLOUD_PROJECT", "").strip()

ZONE = os.getenv(
    "GOOGLE_CLOUD_ZONE",
    "europe-west1-b",
).strip()

REGION = ZONE.rsplit("-", 1)[0]

MACHINE_TYPE = os.getenv(
    "GCP_WINDOWS_MACHINE_TYPE",
    "e2-standard-4",
).strip()

BOOT_DISK_GB = int(
    os.getenv("GCP_WINDOWS_BOOT_DISK_GB", "80")
)

WINDOWS_IMAGE_PROJECT = os.getenv(
    "GCP_WINDOWS_IMAGE_PROJECT",
    "windows-cloud",
)

WINDOWS_IMAGE_FAMILY = os.getenv(
    "GCP_WINDOWS_IMAGE_FAMILY",
    "windows-2022",
)

NETWORK_NAME = os.getenv(
    "GCP_NETWORK",
    "default",
).strip()

SUBNETWORK = os.getenv(
    "GCP_SUBNETWORK",
    "",
).strip()

# External IPs are disabled by default.
# Configure Cloud NAT for outbound internet access.
ALLOW_EXTERNAL_IP = (
    os.getenv("GCP_ALLOW_EXTERNAL_IP", "false").lower()
    == "true"
)

# Optional URL for the Windows guest agent installer.
# The installer must be hosted on HTTPS and independently verified.
GUEST_AGENT_URL = os.getenv(
    "GOLD_SCALPER_GUEST_AGENT_URL",
    "",
).strip()

GUEST_AGENT_VERSION = os.getenv(
    "GOLD_SCALPER_GUEST_AGENT_VERSION",
    "1",
).strip()

INSTANCE_PREFIX = "gold-scalper"

MANAGED_LABEL = "gold-scalper-managed"

OPERATION_TIMEOUT_SECONDS = int(
    os.getenv("GCP_OPERATION_TIMEOUT", "600")
)


# ============================================================
# LOGGING
# ============================================================

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format=(
        "%(asctime)s %(levelname)s "
        "[GoldScalperCloud] %(message)s"
    ),
    handlers=[logging.StreamHandler(sys.stdout)],
)

logger = logging.getLogger("gold_scalper.cloud")


# ============================================================
# ERRORS
# ============================================================

class CloudExecutionError(Exception):
    pass


class CloudConfigurationError(CloudExecutionError):
    pass


class CloudInstanceNotFound(CloudExecutionError):
    pass


class CloudInstanceConflict(CloudExecutionError):
    pass


# ============================================================
# CONFIGURATION MODEL
# ============================================================

@dataclass(frozen=True)
class ExecutionMachineConfig:
    account_id: str
    platform: str
    zone: str = ZONE
    machine_type: str = MACHINE_TYPE
    boot_disk_gb: int = BOOT_DISK_GB

    def __post_init__(self):
        account_id = str(self.account_id).strip()

        if not re.fullmatch(
            r"[A-Za-z0-9_-]{1,80}",
            account_id,
        ):
            raise ValueError("Invalid account ID")

        platform = str(self.platform).upper().strip()

        if platform not in ("MT4", "MT5"):
            raise ValueError(
                "Platform must be MT4 or MT5"
            )

        if self.boot_disk_gb < 50:
            raise ValueError(
                "Windows boot disk must be at least 50 GB"
            )

        if not self.zone:
            raise ValueError("Google Cloud zone is required")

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


# ============================================================
# GOOGLE CLOUD MANAGER
# ============================================================

class GoogleCloudExecutionManager:

    def __init__(self):
        if not PROJECT_ID:
            raise CloudConfigurationError(
                "GOOGLE_CLOUD_PROJECT is required"
            )

        self.instances = compute_v1.InstancesClient()
        self.zones = compute_v1.ZonesClient()

        self.project = PROJECT_ID

        logger.info(
            "Google Cloud execution manager initialized"
        )

    # --------------------------------------------------------
    # INSTANCE NAMING
    # --------------------------------------------------------

    @staticmethod
    def instance_name(account_id: str) -> str:
        safe_id = re.sub(
            r"[^a-z0-9-]",
            "-",
            account_id.lower(),
        )

        safe_id = safe_id.strip("-")

        name = f"{INSTANCE_PREFIX}-{safe_id}"

        return name[:63].rstrip("-")

    # --------------------------------------------------------
    # LABELS
    # --------------------------------------------------------

    @staticmethod
    def instance_labels(
        config: ExecutionMachineConfig,
    ) -> dict:

        safe_account = re.sub(
            r"[^a-z0-9_-]",
            "-",
            config.account_id.lower(),
        )

        return {
            "managed-by": "gold-scalper-ai",
            "account-id": safe_account[:63],
            "platform": config.platform.lower(),
            "application": "gold-scalper",
        }

    # --------------------------------------------------------
    # WINDOWS STARTUP SCRIPT
    # --------------------------------------------------------

    def startup_script(
        self,
        config: ExecutionMachineConfig,
    ) -> str:

        guest_agent_url = GUEST_AGENT_URL

        # No credentials are passed to this script.
        script = r'''
$ErrorActionPreference = "Stop"

$Root = "C:\GoldScalper"
$Logs = Join-Path $Root "logs"

New-Item -ItemType Directory -Force -Path $Root | Out-Null
New-Item -ItemType Directory -Force -Path $Logs | Out-Null

$LogFile = Join-Path $Logs "bootstrap.log"

function Write-Log {
    param([string]$Message)
    Add-Content -Path $LogFile -Value (
        "$(Get-Date -Format o) $Message"
    )
}

Write-Log "Gold Scalper machine bootstrap started."

Write-Log "Waiting for Windows networking."

$NetworkReady = $false

for ($i = 0; $i -lt 60; $i++) {
    try {
        $Response = Invoke-WebRequest `
            -Uri "https://www.google.com" `
            -UseBasicParsing `
            -TimeoutSec 5

        if ($Response.StatusCode -ge 200) {
            $NetworkReady = $true
            break
        }
    }
    catch {
        Start-Sleep -Seconds 5
    }
}

if (-not $NetworkReady) {
    Write-Log "Internet connectivity was not established."
    exit 1
}

Write-Log "Internet connectivity established."

$AgentUrl = "__GUEST_AGENT_URL__"

if ([string]::IsNullOrWhiteSpace($AgentUrl)) {
    Write-Log "Guest agent installer URL is not configured."
    Write-Log "Machine provisioned; awaiting guest agent deployment."
    exit 0
}

if (-not $AgentUrl.StartsWith("https://")) {
    Write-Log "Guest agent URL must use HTTPS."
    exit 1
}

$Installer = Join-Path $Root "guest-agent-installer.exe"

Write-Log "Downloading guest agent installer."

Invoke-WebRequest `
    -Uri $AgentUrl `
    -OutFile $Installer `
    -UseBasicParsing

# The installer must be signed and verified.
# Do not run an unsigned installer downloaded from an
# untrusted or user-controlled location.

$Signature = Get-AuthenticodeSignature $Installer

if ($Signature.Status -ne "Valid") {
    Write-Log "Guest agent signature verification failed."
    Remove-Item $Installer -Force
    exit 1
}

Write-Log "Guest agent installer signature verified."

# Installation arguments will be defined when the
# Windows guest agent is implemented and signed.
Write-Log "Installer downloaded and verified."
Write-Log "Waiting for guest agent installation integration."
'''

        script = script.replace(
            "__GUEST_AGENT_URL__",
            guest_agent_url,
        )

        return script

    # --------------------------------------------------------
    # DISK CONFIGURATION
    # --------------------------------------------------------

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
            "projects/"
            f"{WINDOWS_IMAGE_PROJECT}/global/images/family/"
            f"{WINDOWS_IMAGE_FAMILY}"
        )

        disk.initialize_params = initialize

        return disk

    # --------------------------------------------------------
    # NETWORK CONFIGURATION
    # --------------------------------------------------------

    def create_network_interface(self) -> (
        compute_v1.NetworkInterface
    ):

        interface = compute_v1.NetworkInterface()

        interface.name = NETWORK_NAME

        if SUBNETWORK:
            interface.subnetwork = (
                f"regions/{REGION}/subnetworks/{SUBNETWORK}"
            )

        if ALLOW_EXTERNAL_IP:
            access = compute_v1.AccessConfig()
            access.name = "external-nat"
            access.type_ = "ONE_TO_ONE_NAT"

            interface.access_configs = [access]

        return interface

    # --------------------------------------------------------
    # CREATE INSTANCE
    # --------------------------------------------------------

    def provision_account(
        self,
        config: ExecutionMachineConfig,
    ) -> dict:

        name = self.instance_name(
            config.account_id
        )

        existing = self.get_instance(
            name,
            config.zone,
            allow_missing=True,
        )

        if existing is not None:
            raise CloudInstanceConflict(
                f"Machine already exists: {name}"
            )

        instance = compute_v1.Instance()

        instance.name = name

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
            self.create_network_interface()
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
                key="gold-scalper-account-id",
                value=config.account_id,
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

        # Do not assign an unrestricted service account.
        # A dedicated least-privilege VM service account
        # must be configured when the guest agent is added.

        logger.info(
            "Creating machine for account %s (%s)",
            config.account_id,
            config.platform,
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
                "Google Cloud reports an instance conflict"
            ) from exc

        except GoogleAPICallError as exc:
            raise CloudExecutionError(
                "Google Cloud instance creation failed"
            ) from exc

        created = self.get_instance(
            name,
            config.zone,
        )

        logger.info(
            "Machine created: %s",
            name,
        )

        return self.serialize_instance(created)

    # --------------------------------------------------------
    # WAIT FOR ZONE OPERATION
    # --------------------------------------------------------

    def wait_for_operation(
        self,
        operation_name: str,
        zone: str,
    ) -> None:

        operation_client = (
            compute_v1.ZoneOperationsClient()
        )

        deadline = (
            time.time() + OPERATION_TIMEOUT_SECONDS
        )

        while time.time() < deadline:
            operation = operation_client.get(
                project=self.project,
                zone=zone,
                operation=operation_name,
            )

            if operation.status == (
                compute_v1.Operation.Status.DONE
            ):
                if operation.error:
                    raise CloudExecutionError(
                        "Google Cloud operation failed"
                    )

                return

            time.sleep(3)

        raise TimeoutError(
            "Google Cloud operation timed out"
        )

    # --------------------------------------------------------
    # GET INSTANCE
    # --------------------------------------------------------

    def get_instance(
        self,
        name: str,
        zone: str,
        allow_missing: bool = False,
    ):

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

    # --------------------------------------------------------
    # STATUS
    # --------------------------------------------------------

    def get_status(
        self,
        account_id: str,
        zone: str = ZONE,
    ) -> dict:

        name = self.instance_name(
            account_id
        )

        instance = self.get_instance(
            name,
            zone,
        )

        return self.serialize_instance(
            instance
        )

    # --------------------------------------------------------
    # LIST MANAGED INSTANCES
    # --------------------------------------------------------

    def list_instances(
        self,
        zone: str = ZONE,
    ) -> list[dict]:

        request = compute_v1.ListInstancesRequest(
            project=self.project,
            zone=zone,
            filter=(
                'labels.managed-by="gold-scalper-ai"'
            ),
        )

        results = self.instances.list(request=request)

        return [
            self.serialize_instance(item)
            for item in results
        ]

    # --------------------------------------------------------
    # DELETE INSTANCE
    # --------------------------------------------------------

    def delete_account_machine(
        self,
        account_id: str,
        zone: str = ZONE,
        confirm: bool = False,
    ) -> dict:

        if not confirm:
            raise CloudExecutionError(
                "Deletion requires explicit confirmation"
            )

        name = self.instance_name(
            account_id
        )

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

        labels = instance.labels or {}

        if labels.get("managed-by") != (
            "gold-scalper-ai"
        ):
            raise CloudExecutionError(
                "Refusing to delete an unmanaged instance"
            )

        operation = self.instances.delete(
            project=self.project,
            zone=zone,
            instance=name,
        )

        self.wait_for_operation(
            operation.name,
            zone,
        )

        logger.info(
            "Deleted execution machine %s",
            name,
        )

        return {
            "success": True,
            "removed": True,
            "instance": name,
        }

    # --------------------------------------------------------
    # SERIALIZATION
    # --------------------------------------------------------

    @staticmethod
    def serialize_instance(instance) -> dict:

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

        return {
            "name": instance.name,
            "status": instance.status,
            "zone": instance.zone.split("/")[-1],
            "machine_type": (
                instance.machine_type.split("/")[-1]
            ),
            "account_id": labels.get("account-id"),
            "platform": labels.get("platform"),
            "internal_ip": internal_ip,
            "external_ip": external_ip,
            "managed": (
                labels.get("managed-by")
                == "gold-scalper-ai"
            ),
        }


# ============================================================
# COMMAND LINE INTERFACE
# ============================================================

def main() -> int:

    parser = argparse.ArgumentParser(
        description=(
            "Gold Scalper AI Google Cloud execution manager"
        )
    )

    subparsers = parser.add_subparsers(
        dest="action",
        required=True,
    )

    create_parser = subparsers.add_parser(
        "create"
    )

    create_parser.add_argument(
        "--account-id",
        required=True,
    )

    create_parser.add_argument(
        "--platform",
        choices=["MT4", "MT5"],
        required=True,
    )

    status_parser = subparsers.add_parser(
        "status"
    )

    status_parser.add_argument(
        "--account-id",
        required=True,
    )

    delete_parser = subparsers.add_parser(
        "delete"
    )

    delete_parser.add_argument(
        "--account-id",
        required=True,
    )

    delete_parser.add_argument(
        "--confirm",
        action="store_true",
    )

    subparsers.add_parser("list")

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
                args.account_id,
                confirm=args.confirm,
            )

        elif args.action == "list":
            result = manager.list_instances()

        else:
            parser.error("Unknown action")
            return 2

        import json

        print(
            json.dumps(
                result,
                indent=2,
            )
        )

        return 0

    except (
        CloudExecutionError,
        CloudConfigurationError,
        GoogleAPICallError,
        ValueError,
        TimeoutError,
    ) as exc:

        logger.error(
            "Operation failed: %s",
            str(exc),
        )

        return 1


if __name__ == "__main__":
    raise SystemExit(main())
