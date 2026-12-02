"use strict";

import { api } from "./api-client.js";

export async function checkAdmin() {
  const panel = document.getElementById("adminPanel");
  if (!panel) return;

  try {
    await api("/api/admin/overview");
    panel.hidden = false;
  } catch {
    panel.hidden = true;
  }
}

export async function adminLoad(kind) {
  const routes = {
    customers: "/api/admin/customers",
    accounts: "/api/admin/accounts",
    agents: "/api/admin/agents",
    audit: "/api/admin/audit"
  };

  const output = document.getElementById("adminData");

  if (!output || !routes[kind]) return;

  output.textContent = "Loading…";

  try {
    const data = await api(routes[kind]);
    output.textContent = JSON.stringify(data, null, 2);
  } catch (error) {
    output.textContent = error?.message || "API unavailable";
  }
}

export async function adminAssignVip() {
  const email =
    document.getElementById("vipEmail")?.value?.trim() || "";

  const code =
    document.getElementById("vipCode")?.value?.trim().toUpperCase() || "";

  if (
    !email ||
    !["BOSSMODE98", "BOSSMODE99"].includes(code)
  ) {
    alert("Enter a customer email and a valid VIP code.");
    return;
  }

  try {
    await api("/api/admin/vip/assign", {
      method: "POST",
      body: JSON.stringify({ email, code })
    });

    alert("VIP assignment created.");
  } catch (error) {
    alert(error?.message || "VIP assignment failed.");
  }
}

export async function adminRevokeVip() {
  const userId =
    document.getElementById("revokeUserId")?.value?.trim() || "";

  const code =
    document.getElementById("revokeVipCode")?.value?.trim().toUpperCase() || "";

  if (
    !userId ||
    !["BOSSMODE98", "BOSSMODE99"].includes(code)
  ) {
    alert("Enter the user ID and a valid VIP code.");
    return;
  }

  try {
    await api("/api/admin/vip/revoke", {
      method: "POST",
      body: JSON.stringify({
        user_id: userId,
        code
      })
    });

    alert("VIP revoked.");
  } catch (error) {
    alert(error?.message || "VIP revocation failed.");
  }
}

export async function adminRotateAgent() {
  const agentId =
    document.getElementById("agentIdRotate")?.value?.trim() || "";

  if (!agentId) {
    alert("Enter an agent ID.");
    return;
  }

  try {
    const data = await api("/api/admin/agents/rotate-secret", {
      method: "POST",
      body: JSON.stringify({ agent_id: agentId })
    });

    if (!data.agent_secret) {
      alert("The API did not return an agent secret.");
      return;
    }

    prompt(
      "One-time agent secret. Update AGENT_SECRET on the Oracle host.",
      data.agent_secret
    );
  } catch (error) {
    alert(error?.message || "Secret rotation failed.");
  }
}

export async function adminReassignAccount() {
  const accountId = Number(
    document.getElementById("reassignAccountId")?.value
  );

  const agentId =
    document.getElementById("reassignAgentId")?.value?.trim() || "";

  if (
    !Number.isInteger(accountId) ||
    accountId <= 0 ||
    !agentId
  ) {
    alert("Enter a valid account ID and agent ID.");
    return;
  }

  try {
    const data = await api(
      `/api/admin/accounts/${accountId}/reassign`,
      {
        method: "POST",
        body: JSON.stringify({ agent_id: agentId })
      }
    );

    if (!data.ea_token) {
      alert("The API did not return a new EA token.");
      return;
    }

    prompt(
      "New EA token generated. Keep this copy secure.",
      data.ea_token
    );
  } catch (error) {
    alert(error?.message || "Account reassignment failed.");
  }
}

export async function adminRiskUnlock() {
  const accountId = Number(
    document.getElementById("reassignAccountId")?.value
  );

  if (!Number.isInteger(accountId) || accountId <= 0) {
    alert("Enter a valid account ID.");
    return;
  }

  try {
    const data = await api(
      `/api/admin/accounts/${accountId}/risk-unlock`,
      {
        method: "POST",
        body: "{}"
      }
    );

    alert(data.notice || "Risk unlock request completed.");
  } catch (error) {
    alert(error?.message || "Risk unlock failed.");
  }
}

export async function adminSetCapacity() {
  const agentId =
    document.getElementById("agentIdRotate")?.value?.trim() || "";

  const capacity = Number(
    document.getElementById("agentCapacity")?.value
  );

  if (
    !agentId ||
    !Number.isInteger(capacity) ||
    capacity < 1
  ) {
    alert("Enter a valid agent ID and capacity.");
    return;
  }

  try {
    const data = await api(
      `/api/admin/agents/${encodeURIComponent(agentId)}/capacity`,
      {
        method: "PUT",
        body: JSON.stringify({ capacity })
      }
    );

    alert(`Capacity set to ${data.capacity ?? capacity}.`);
  } catch (error) {
    alert(error?.message || "Capacity update failed.");
  }
}

/*
 * Expose functions for existing HTML onclick handlers
 * and the classic apps/web/app.js file.
 */
if (typeof window !== "undefined") {
  window.checkAdmin = checkAdmin;
  window.adminLoad = adminLoad;
  window.adminAssignVip = adminAssignVip;
  window.adminRevokeVip = adminRevokeVip;
  window.adminRotateAgent = adminRotateAgent;
  window.adminReassignAccount = adminReassignAccount;
  window.adminRiskUnlock = adminRiskUnlock;
  window.adminSetCapacity = adminSetCapacity;
}
