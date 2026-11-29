import { api } from './api-client.js';

// Starts a server-side Flutterwave checkout. The backend verifies the
// transaction independently; the browser redirect is never payment proof.
export const checkout = (plan_code, currency = 'USD') =>
  api('/api/payments/flutterwave/initialize', {
    method: 'POST',
    body: JSON.stringify({ plan_code, currency }),
  });

export const paymentHistory = () => api('/api/dashboard/payments');
