
"""
GOLD SCALPER AI
File: services/cloud_execution/worker.py

GOOGLE CLOUD EXECUTION INFRASTRUCTURE MANAGER

Architecture:
    Render API
        |
        v
    Google Cloud Execution Manager
        |
        +---- Exness MT4 account -> Dedicated Windows VM
        |
        +---- Exness MT5 account -> Dedicated Windows VM

Responsibilities:
    - Create one dedicated Windows VM per trading account.
    - Support separate MT4 and MT5 environments.
    - Apply account-specific machine names and labels.
    - Use Google Cloud Application Default Credentials.
    - Keep broker passwords out of VM metadata.
    - Disable public IP addresses by default.
    - Check machine status.
    - List managed machines.
    - Safely delete managed machines.

IMPORTANT:
    This file creates infrastructure only.

    It does NOT yet:
    - Install MT4 or MT5.
    - Log in to Exness.
    - Install or attach the Gold Scalper EA.
    - Receive broker passwords.
    - Start live trading.

Those responsibilities belong to the Windows guest agent
and secure account-provisioning system.

Dependencies:
    pip install google-cloud-compute google-auth

Required environment:
    GOOGLE_CLOUD_PROJECT
    GOOGLE_CLOUD_ZONE

Optional environment:
    GCP_WINDOWS_MACHINE_TYPE
    GCP_WINDOWS_BOOT_DISK_GB
    GCP_WINDOWS_IMAGE_PROJECT
    GCP_WINDOWS_IMAGE_FAMILY
    GCP_NETWORK
    GCP_SUBNETWORK
    GCP_ALLOW_EXTERNAL_IP
    GCP_OPERATION_TIMEOUT
    GOLD_SCALPER_GUEST_AGENT_URL
    GOLD_SCALPER_GUEST_AGENT_VERSION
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

PROJECT_ID = os.getenv(
    "GOOGLE_CLOUD_PROJECT",
    "",
).strip()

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
    os.getenv(
        "GCP_WINDOWS_BOOT_DISK_GB",
        "100",
    )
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
    ).lower() == "true"
)

GUEST_AGENT_URL = os.getenv(
    "GOLD_SCALPER_GUEST_AGENT_URL",
    "",
).strip()

GUEST_AGENT_VERSION = os.getenv(
    "GOLD_SCALPER_GUEST_AGENT_VERSION",
    "1",
).strip()

INSTANCE_PREFIX = "gold-scalper"

MANAGED_LABEL_VALUE = "gold-scalper-ai"

OPERATION_TIMEOUT_SECONDS = int(
    os.getenv(
        "GCP_OPERATION_TIMEOUT",
        "600",
    )
)

POLL_INTERVAL_SECONDS = 3

MAX_ACCOUNT_ID_LENGTH = 50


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
        "[GoldScalperCloud] %(message)s"
    ),
    handlers=[
        logging.StreamHandler(sys.stdout)
    ],
)

logger = logging.getLogger(
    "gold_scalper.cloud"
)


# ============================================================
# EXCEPTIONS
# ============================================================

class CloudExecutionError(Exception):
    """Base cloud execution exception."""


class CloudConfigurationError(
    CloudExecutionError
):
    """Invalid cloud configuration."""


class CloudInstanceNotFound(
    CloudExecutionError
):
    """Requested VM does not exist."""


class CloudInstanceConflict(
    CloudExecutionError
):
    """A VM already exists for the account."""


class CloudOperationTimeout(
    CloudExecutionError
):
    """Google Cloud operation timed out."""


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

        account_id = str(
            self.account_id
        ).strip()

        if not re.fullmatch(
            r"[A-Za-z0-9_-]{1,50}",
            account_id,
        ):
            raise ValueError(
                "Invalid account ID"
            )

        platform = str(
            self.platform
        ).strip().upper()

        if platform not in {
            "MT4",
            "MT5",
        }:
            raise ValueError(
                "Platform must be MT4 or MT5"
            )

        if not self.zone:
            raise ValueError(
                "Google Cloud zone is required"
            )

        if not self.machine_type:
            raise ValueError(
                "Machine type is required"
            )

        if self.boot_disk_gb < 50:
            raise ValueError(
                "Windows disk must be at least 50 GB"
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


# ============================================================
# GOOGLE CLOUD EXECUTION MANAGER
# ============================================================

class GoogleCloudExecutionManager:

    def __init__(self):

        if not PROJECT_ID:
            raise CloudConfigurationError(
                "GOOGLE_CLOUD_PROJECT is required"
            )

        if not ZONE:
            raise CloudConfigurationError(
                "GOOGLE_CLOUD_ZONE is required"
            )

        if not NETWORK_NAME:
            raise CloudConfigurationError(
                "GCP_NETWORK is required"
            )

        if BOOT_DISK_GB < 50:
            raise CloudConfigurationError(
                "Windows boot disk must be at least 50 GB"
            )

        self.project = PROJECT_ID

        self.instances = (
            compute_v1.InstancesClient()
        )

        self.operation_client = (
            compute_v1.ZoneOperationsClient()
        )

        logger.info(
            "Google Cloud manager initialized"
        )

        logger.info(
            "Project: %s",
            self.project,
        )

        logger.info(
            "Default zone: %s",
            ZONE,
        )

    # ========================================================
    # ACCOUNT ID NORMALIZATION
    # ========================================================

    @staticmethod
    def normalize_account_id(
        account_id: str,
    ) -> str:

        value = str(
            account_id
        ).strip()

        if not re.fullmatch(
            r"[A-Za-z0-9_-]{1,50}",
            value,
        ):
            raise ValueError(
                "Invalid account ID"
            )

        return value

    # ========================================================
    # INSTANCE NAME
    # ========================================================

    @classmethod
    def instance_name(
        cls,
        account_id: str,
    ) -> str:

        account_id = (
            cls.normalize_account_id(
                account_id
            )
        )

        safe_id = re.sub(
            r"[^a-z0-9-]",
            "-",
            account_id.lower(),
        )

        safe_id = safe_id.strip("-")

        name = (
            f"{INSTANCE_PREFIX}-{safe_id}"
        )

        return name[:63].rstrip("-")

    # ========================================================
    # LABELS
    # ========================================================

    @classmethod
    def instance_labels(
        cls,
        config: ExecutionMachineConfig,
    ) -> dict:

        account_id = (
            cls.normalize_account_id(
                config.account_id
            )
        )

        safe_account = re.sub(
            r"[^a-z0-9_-]",
            "-",
            account_id.lower(),
        )

        return {
            "managed-by": MANAGED_LABEL_VALUE,
            "account-id": safe_account[:63],
            "platform": config.platform.lower(),
            "application": "gold-scalper",
        }

    # ========================================================
    # WINDOWS STARTUP SCRIPT
    # ========================================================

    def startup_script(
        self,
        config: ExecutionMachineConfig,
    ) -> str:

        # Broker credentials are deliberately excluded.
        # This script only prepares the Windows machine.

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

Write-Log "Gold Scalper bootstrap started."

$Platform = "__PLATFORM__"
$AccountId = "__ACCOUNT_ID__"
$AgentUrl = "__AGENT_URL__"

Write-Log "Platform selected: $Platform"
Write-Log "Account environment prepared."

# Wait for outbound networking.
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

    Write-Log "Network connection unavailable."
    exit 1

}

Write-Log "Outbound networking available."

if ([string]::IsNullOrWhiteSpace($AgentUrl)) {

    Write-Log "Guest agent installer URL not configured."
    Write-Log "Awaiting secure guest agent deployment."

    exit 0

}

if (-not $AgentUrl.StartsWith("https://")) {

    Write-Log "Guest agent URL must use HTTPS."
    exit 1

}

$Installer = Join-Path `
    $Root `
    "guest-agent-installer.exe"

Write-Log "Downloading guest agent installer."

Invoke-WebRequest `
    -Uri $AgentUrl `
    -OutFile $Installer `
    -UseBasicParsing

$Signature = Get-AuthenticodeSignature $Installer

if ($Signature.Status -ne "Valid") {

    Write-Log "Installer signature validation failed."

    Remove-Item `
        $Installer `
        -Force `
        -ErrorAction SilentlyContinue

    exit 1

}

Write-Log "Installer signature verified."

# Installation is intentionally not executed here.
# The signed installer must have a defined installation
# contract and secure enrollment mechanism before execution.

Write-Log "Installer downloaded and verified."
Write-Log "Guest agent installation integration pending."
'''

        replacements = {
            "__PLATFORM__": config.platform,
            "__ACCOUNT_ID__": config.account_id,
            "__AGENT_URL__": GUEST_AGENT_URL,
        }

        for placeholder, value in replacements.items():

            script = script.replace(
                placeholder,
                value,
            )

        return script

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
            f"/global/images/family/"
            f"{WINDOWS_IMAGE_FAMILY}"
        )

        disk.initialize_params = initialize

        return disk

    # ========================================================
    # NETWORK INTERFACE
    # ========================================================

    def create_network_interface(
        self,
    ) -> compute_v1.NetworkInterface:

        interface = (
            compute_v1.NetworkInterface()
        )

        # Interface name is nic0.
        # The network is specified separately.

        interface.name = "nic0"

        interface.network = (
            f"global/networks/{NETWORK_NAME}"
        )

        if SUBNETWORK:

            interface.subnetwork = (
                f"regions/{REGION}"
                f"/subnetworks/{SUBNETWORK}"
            )

        # No external IP by default.
        # Configure Cloud NAT for outbound internet.

        if ALLOW_EXTERNAL_IP:

            access = (
                compute_v1.AccessConfig()
            )

            access.name = "external-nat"

            access.type_ = "ONE_TO_ONE_NAT"

            interface.access_configs = [
                access
            ]

        return interface

    # ========================================================
    # INSTANCE RESOURCE
    # ========================================================

    def build_instance(
        self,
        config: ExecutionMachineConfig,
    ) -> compute_v1.Instance:

        instance = compute_v1.Instance()

        instance.name = (
            self.instance_name(
                config.account_id
            )
        )

        instance.machine_type = (
            f"zones/{config.zone}"
            f"/machineTypes/{config.machine_type}"
        )

        instance.labels = (
            self.instance_labels(config)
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
            items=[
                "gold-scalper-execution"
            ]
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

        deadline = (
            time.monotonic()
            + OPERATION_TIMEOUT_SECONDS
        )

        while time.monotonic() < deadline:

            operation = (
                self.operation_client.get(
                    project=self.project,
                    zone=zone,
                    operation=operation_name,
                )
            )

            if operation.status == (
                compute_v1.Operation.Status.DONE
            ):

                if operation.error:

                    raise CloudExecutionError(
                        "Google Cloud operation failed"
                    )

                return

            time.sleep(
                POLL_INTERVAL_SECONDS
            )

        raise CloudOperationTimeout(
            "Google Cloud operation timed out"
        )

    # ========================================================
    # GET INSTANCE
    # ========================================================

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

    # ========================================================
    # CREATE ACCOUNT MACHINE
    # ========================================================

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
                "A machine already exists for this account"
            )

        instance = self.build_instance(
            config
        )

        logger.info(
            "Provisioning account machine: %s (%s)",
            name,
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

            logger.exception(
                "Google Cloud API error during provisioning"
            )

            raise CloudExecutionError(
                "Google Cloud provisioning failed"
            ) from exc

        created = self.get_instance(
            name,
            config.zone,
        )

        logger.info(
            "Machine created: %s",
            name,
        )

        return self.serialize_instance(
            created
        )

    # ========================================================
    # MACHINE STATUS
    # ========================================================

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

    # ========================================================
    # LIST MANAGED MACHINES
    # ========================================================

    def list_instances(
        self,
        zone: str = ZONE,
    ) -> list[dict]:

        request = (
            compute_v1.ListInstancesRequest(
                project=self.project,
                zone=zone,
                filter=(
                    'labels.managed-by="'
                    f'{MANAGED_LABEL_VALUE}"'
                ),
            )
        )

        results = self.instances.list(
            request=request
        )

        return [
            self.serialize_instance(item)
            for item in results
        ]

    # ========================================================
    # DELETE ACCOUNT MACHINE
    # ========================================================

    def delete_account_machine(
        self,
        account_id: str,
        zone: str = ZONE,
        confirm: bool = False,
    ) -> dict:

        if confirm is not True:

            raise CloudExecutionError(
                "Explicit deletion confirmation required"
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
            MANAGED_LABEL_VALUE
        ):

            raise CloudExecutionError(
                "Refusing to delete an unmanaged machine"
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
            "Deleted managed machine: %s",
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
        instance,
    ) -> dict:

        external_ip = None
        internal_ip = None

        for interface in (
            instance.network_interfaces or []
        ):

            internal_ip = (
                interface.network_i_p
            )

            for access in (
                interface.access_configs or []
            ):

                if access.nat_i_p:
                    external_ip = access.nat_i_p

        labels = (
            instance.labels or {}
        )

        zone = (
            instance.zone.split("/")[-1]
            if instance.zone else None
        )

        machine_type = (
            instance.machine_type.split("/")[-1]
            if instance.machine_type else None
        )

        return {

            "name": instance.name,

            "status": instance.status,

            "zone": zone,

            "machine_type": machine_type,

            "account_id": labels.get(
                "account-id"
            ),

            "platform": labels.get(
                "platform"
            ),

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
            "Gold Scalper AI Google Cloud manager"
        )
    )

    subparsers = parser.add_subparsers(
        dest="action",
        required=True,
    )

    create_parser = (
        subparsers.add_parser("create")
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

    status_parser = (
        subparsers.add_parser("status")
    )

    status_parser.add_argument(
        "--account-id",
        required=True,
    )

    delete_parser = (
        subparsers.add_parser("delete")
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

        manager = (
            GoogleCloudExecutionManager()
        )

        if args.action == "create":

            config = ExecutionMachineConfig(
                account_id=args.account_id,
                platform=args.platform,
            )

            result = (
                manager.provision_account(
                    config
                )
            )

        elif args.action == "status":

            result = manager.get_status(
                args.account_id
            )

        elif args.action == "delete":

            result = (
                manager.delete_account_machine(
                    args.account_id,
                    confirm=args.confirm,
                )
            )

        elif args.action == "list":

            result = manager.list_instances()

        else:

            parser.error(
                "Unknown action"
            )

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
        GoogleAPICallError,
        ValueError,
        TimeoutError,
    ) as exc:

        logger.error(
            "Cloud operation failed: %s",
            str(exc),
        )

        return 1


if __name__ == "__main__":

    raise SystemExit(
        main()
    )
