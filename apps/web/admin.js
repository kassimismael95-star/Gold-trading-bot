
async function checkAdmin() {
  const panel = document.getElementById("adminPanel");
  if (!panel) return;

  try {
    const response = await api("/api/admin/overview");
    panel.hidden = !response.ok;
  } catch {
    panel.hidden = true;
  }
}

async function adminLoad(kind) {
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
    const response = await api(routes[kind]);
    const data = await response.json();

    output.textContent = response.ok
      ? JSON.stringify(data, null, 2)
      : (data.error || "Request failed");
  } catch {
    output.textContent = "API unavailable";
  }
}

async function adminAssignVip() {
  const email = document.getElementById("vipEmail")?.value?.trim();
  const code = document.getElementById("vipCode")?.value?.trim();

  if (!email || !["BOSSMODE98", "BOSSMODE99"].includes(code)) {
    alert("Enter a customer email and a valid VIP code.");
    return;
  }

  try {
    const response = await api("/api/admin/vip/assign", {
      method: "POST",
      body: JSON.stringify({ email, code })
    });

    const data = await response.json();

    alert(
      response.ok
        ? "VIP assignment created."
        : (data.error || "VIP assignment failed.")
    );
  } catch {
    alert("API unavailable.");
  }
}

async function adminRevokeVip() {
  const userId = document.getElementById("revokeUserId")?.value?.trim();
  const code = document.getElementById("revokeVipCode")?.value?.trim();

  if (!userId || !["BOSSMODE98", "BOSSMODE99"].includes(code)) {
    alert("Enter the user ID and a valid VIP code.");
    return;
  }

  try {
    const response = await api("/api/admin/vip/revoke", {
      method: "POST",
      body: JSON.stringify({
        user_id: userId,
        code
      })
    });

    const data = await response.json();

    alert(
      response.ok
        ? "VIP revoked."
        : (data.error || "VIP revocation failed.")
    );
  } catch {
    alert("API unavailable.");
  }
}

async function adminRotateAgent() {
  const agentId = document.getElementById("agentIdRotate")?.value?.trim();

  if (!agentId) {
    alert("Enter an agent ID.");
    return;
  }

  try {
    const response = await api("/api/admin/agents/rotate-secret", {
      method: "POST",
      body: JSON.stringify({ agent_id: agentId })
    });

    const data = await response.json();

    if (response.ok) {
      prompt(
        "One-time agent secret. Update AGENT_SECRET on the Oracle host.",
        data.agent_secret
      );
    } else {
      alert(data.error || "Secret rotation failed.");
    }
  } catch {
    alert("API unavailable.");
  }
}

async function adminReassignAccount() {
  const accountId = Number(
    document.getElementById("reassignAccountId")?.value
  );
  const agentId = document.getElementById("reassignAgentId")?.value?.trim();

  if (!Number.isInteger(accountId) || accountId <= 0 || !agentId) {
    alert("Enter a valid account ID and agent ID.");
    return;
  }

  try {
    const response = await api(
      `/api/admin/accounts/${accountId}/reassign`,
      {
        method: "POST",
        body: JSON.stringify({ agent_id: agentId })
      }
    );

    const data = await response.json();

    if (response.ok) {
      prompt(
        "New EA token generated. Keep this copy secure.",
        data.ea_token
      );
    } else {
      alert(data.error || "Account reassignment failed.");
    }
  } catch {
    alert("API unavailable.");
  }
}

async function adminRiskUnlock() {
  const accountId = Number(
    document.getElementById("reassignAccountId")?.value
  );

  if (!Number.isInteger(accountId) || accountId <= 0) {
    alert("Enter a valid account ID.");
    return;
  }

  try {
    const response = await api(
      `/api/admin/accounts/${accountId}/risk-unlock`,
      {
        method: "POST",
        body: "{}"
      }
    );

    const data = await response.json();

    alert(
      response.ok
        ? (data.notice || "Risk lock cleared.")
        : (data.error || "Risk unlock failed.")
    );
  } catch {
    alert("API unavailable.");
  }
}

async function adminSetCapacity() {
  const agentId = document.getElementById("agentIdRotate")?.value?.trim();
  const capacity = Number(
    document.getElementById("agentCapacity")?.value
  );

  if (!agentId || !Number.isInteger(capacity) || capacity < 1) {
    alert("Enter a valid agent ID and capacity.");
    return;
  }

  try {
    const response = await api(
      `/api/admin/agents/${encodeURIComponent(agentId)}/capacity`,
      {
        method: "PUT",
        body: JSON.stringify({ capacity })
      }
    );

    const data = await response.json();

    alert(
      response.ok
        ? `Capacity set to ${data.capacity}.`
        : (data.error || "Capacity update failed.")
    );
  } catch {
    alert("API unavailable.");
  }
}
