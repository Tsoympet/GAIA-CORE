import { API_BASE } from './base';

export async function getAudioStatus(): Promise<unknown> {
  const response = await fetch(`${API_BASE}/audio/status`);
  if (!response.ok) {
    throw new Error((await response.text()) || `HTTP ${response.status}`);
  }
  return response.json();
}
