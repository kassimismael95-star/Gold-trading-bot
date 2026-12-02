"use strict";

import { api } from "./api-client.js";

/**
 * Retrieve the authenticated user's wallet summary.
 *
 * @returns {Promise<object>}
 */
export async function walletSummary() {
  return api("/api/wallet/summary");
}
