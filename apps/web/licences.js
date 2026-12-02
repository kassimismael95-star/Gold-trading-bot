
import { api } from './api-client.js';

export const activateLicence = (code) => api('/api/licences/activate', {
  method: 'POST',
  body: JSON.stringify({ code }),
});

export const licenceStatus = () => api('/api/licences/status');
