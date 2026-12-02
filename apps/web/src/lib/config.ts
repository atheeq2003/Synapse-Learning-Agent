// The API address the browser calls, read once for the whole web app. A production build must be
// given it: falling back to localhost would ship a site whose calls and cookies never work.
function apiBaseUrl(): string {
  const value = process.env.NEXT_PUBLIC_API_BASE_URL;
  if (value) return value;
  if (process.env.NODE_ENV === "production") {
    throw new Error("NEXT_PUBLIC_API_BASE_URL must be set for a production build");
  }
  return "http://localhost:8000";
}

export const API_BASE_URL = apiBaseUrl();
