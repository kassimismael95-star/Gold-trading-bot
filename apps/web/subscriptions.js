"use strict";

import { api } from "./api-client.js";

/**
 * Get the current user's subscription status.
 *
 * @returns {Promise<object>}
 */
export async function subscriptionStatus() {
  return api("/api/subscriptions/status");
}
