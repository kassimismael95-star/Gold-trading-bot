"use strict";

/*
 * GOLD SCALPER AI
 * Shared authenticated API client.
 *
 * Access token is stored in session memory only.
 * It is not saved in localStorage or sessionStorage.
 */

let accessToken = null;

/**
 * Set the access token after login or registration.
 *
 * @param {string|null} token
 */
export function setAccessToken(token) {
  accessToken = token || null;
}

/**
 * Get the current in-memory access token.
 *
 * @returns {string|null}
 */
export function getAccessToken() {
  return accessToken;
}

/**
 * Clear the current access token.
 */
export function clearAccessToken() {
  accessToken = null;
}

/**
 * Make an authenticated API request.
 *
 * @param {string} path
 * @param {object} options
 * @returns {Promise<object>}
 */
export async function api(path, options = {}) {
  if (typeof path !== "string" || !path.trim()) {
    throw new Error("API path is required.");
  }

  const requestOptions = { ...options };

  const headers = new Headers(requestOptions.headers || {});

  const hasBody =
    requestOptions.body !== undefined &&
    requestOptions.body !== null;

  const isFormData =
    typeof FormData !== "undefined" &&
    requestOptions.body instanceof FormData;

  if (hasBody && !isFormData && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  if (
    accessToken &&
    !headers.has("Authorization")
  ) {
    headers.set(
      "Authorization",
      `Bearer ${accessToken}`
    );
  }

  requestOptions.headers = headers;

  let response;

  try {
    response = await fetch(path, requestOptions);
  } catch {
    throw new Error(
      "Could not connect to the API. Check your internet connection and try again."
    );
  }

  let body = {};

  if (response.status !== 204) {
    const contentType =
      response.headers.get("content-type") || "";

    if (contentType.includes("application/json")) {
      body = await response.json().catch(() => ({}));
    } else {
      const text = await response.text().catch(() => "");
      body = text ? { message: text } : {};
    }
  }

  if (!response.ok) {
    const message =
      body.error ||
      body.message ||
      `Request failed (${response.status})`;

    throw new Error(message);
  }

  return body;
}
