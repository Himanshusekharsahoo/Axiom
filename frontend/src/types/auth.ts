/**
 * Authentication and User Types matching backend Pydantic schemas.
 */

export interface User {
  id: string;
  email: string;
  full_name: string | null;
  role?: string | null;
  is_active: boolean;
  is_verified?: boolean;
  created_at: string;
}

export interface AccountSecurityResponse {
  has_password: boolean;
  google_linked: boolean;
  auth_methods: Array<"password" | "google">;
  google: { email: string | null; email_verified: boolean } | null;
}

export interface UserProfileUpdateRequest {
  full_name: string;
}

export interface UserLoginRequest {
  email: string;
  password: string;
}

export interface UserRegisterRequest {
  email: string;
  password: string;
  full_name?: string | null;
}

export interface TokenResponse {
  access_token: string;
  refresh_token: string;
  token_type: string;
  expires_in: number; // 900 seconds (15 minutes)
}

export interface RefreshTokenRequest {
  refresh_token: string;
}

export interface LogoutRequest {
  refresh_token: string;
}

export interface SessionResponse {
  user: User | null;
  access_token: string | null;
  expires_in: number | null;
}

export interface GoogleAuthStartRequest {
  mode?: "signin" | "signup";
  returnTo?: string;
}

export interface GoogleAuthStartResponse {
  authorization_url: string;
}

export interface GoogleAuthCallbackRequest {
  code: string;
  state: string;
}

export interface GoogleAuthCallbackResponse extends SessionResponse {
  return_to?: string;
}

export interface GoogleAuthLinkRequest {
  password: string;
}

export type AuthSyncMessageType =
  | "SESSION_REFRESHED"
  | "SESSION_INVALIDATED"
  | "LOGOUT_REQUESTED"
  | "AUTH_STATE_CHANGED";

export interface AuthSyncMessage {
  type: AuthSyncMessageType;
  timestamp: number;
  userId?: string;
}
