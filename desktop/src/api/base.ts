// Vite proxies relative API URLs in development. In a packaged Linux webview
// the same paths belong to Tauri's embedded assets, not the Python runtime.
export const API_BASE = window.location.protocol === 'tauri:' ? 'http://127.0.0.1:8000' : '';
