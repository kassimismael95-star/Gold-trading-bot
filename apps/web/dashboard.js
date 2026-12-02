"use strict";

import { listAccounts } from "./accounts.js";

/**
 * Refresh the account panel.
 *
 * @param {Function} render
 */
export async function refreshAccountPanel(render) {
  if (typeof render !== "function") {
    throw new TypeError("render must be a function.");
  }

  try {
    const accounts = await listAccounts();
    render(accounts);
  } catch (error) {
    render({
      error: error?.message || "Could not refresh accounts."
    });
  }
}
