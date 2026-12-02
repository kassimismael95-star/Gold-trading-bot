"use strict";

import { api } from "./api-client.js";

/*
 * GOLD SCALPER AI
 * Flutterwave payment integration.
 *
 * Checkout is initialized by the backend.
 * The frontend redirect is NOT proof of payment.
 * Payment verification and licence activation must
 * be completed securely by the backend.
 */

/**
 * Start a Flutterwave checkout session.
 *
 * @param {string} plan_code
 * @param {string} currency
 * @returns {Promise<object>}
 */
export async function checkout(plan_code, currency = "USD") {
  if (
    typeof plan_code !== "string" ||
    !plan_code.trim()
  ) {
    throw new Error("A subscription plan is required.");
  }

  if (
    typeof currency !== "string" ||
    !/^[A-Za-z]{3}$/.test(currency)
  ) {
    throw new Error("Invalid currency code.");
  }

  return api("/api/payments/flutterwave/initialize", {
    method: "POST",
    body: JSON.stringify({
      plan_code: plan_code.trim(),
      currency: currency.toUpperCase()
    })
  });
}

/**
 * Retrieve the authenticated customer's payment history.
 *
 * @returns {Promise<object>}
 */
export async function paymentHistory() {
  return api("/api/dashboard/payments");
}
