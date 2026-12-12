"use client";

import React, { useEffect, useRef, useState, type FormEvent } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { ArrowLeft, ArrowRight, Lock } from "lucide-react";
import { AuthApiError, authApi } from "@/lib/api/auth";
import { useAuthStore } from "@/lib/auth-store";
import { getSafeRedirectPath } from "@/lib/safe-redirect";
import { Spinner } from "@/components/ui/Spinner";

function mapGoogleOAuthError(errorCode: string): string {
  switch (errorCode) {
    case "access_denied":
      return "Google sign-in was cancelled. You can try again or sign in with your email and password.";
    case "temporarily_unavailable":
    case "server_error":
      return "Google authentication is temporarily unavailable. Please try again in a moment.";
    default:
      return "Google authentication could not be completed. Please try again.";
  }
}

function safeGoogleCallbackError(error: unknown): string {
  if (error instanceof AuthApiError) {
    if (error.code === "INVALID_OAUTH_STATE" || error.status === 401) {
      return "This Google sign-in attempt expired or could not be validated. Start a new sign-in attempt.";
    }
    if (error.status === 403) return "Google sign-in could not be securely completed. Start a new sign-in attempt.";
    if (error.status === 503 || (error.status !== undefined && error.status >= 500)) {
      return "Google sign-in is temporarily unavailable. Please try again in a moment.";
    }
  }
  if (error instanceof TypeError) {
    return "A network problem interrupted Google sign-in. Check your connection and start a new sign-in attempt.";
  }
  return "Google authentication could not be completed. Please start a new sign-in attempt.";
}

function safeAccountLinkError(error: unknown): string {
  if (error instanceof AuthApiError) {
    if (error.status === 401) return "The password could not be verified. Check it and try again.";
    if (error.status === 403) return "This account cannot be linked with the current sign-in attempt.";
    if (error.status === 503 || (error.status !== undefined && error.status >= 500)) {
      return "Account linking is temporarily unavailable. Please try again in a moment.";
    }
  }
  if (error instanceof TypeError) return "A network problem interrupted account linking. Check your connection and try again.";
  return "The Google account could not be linked. Check your password and try again.";
}

export function GoogleCallbackClient() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const setSession = useAuthStore((state) => state.setSession);
  const processedRef = useRef(false);

  const [status, setStatus] = useState<"loading" | "error" | "link_required">("loading");
  const [errorMessage, setErrorMessage] = useState("");
  const [linkEmail, setLinkEmail] = useState("");
  const [linkPassword, setLinkPassword] = useState("");
  const [isLinking, setIsLinking] = useState(false);

  useEffect(() => {
    if (processedRef.current) return;
    processedRef.current = true;

    const oauthError = searchParams.get("error");
    if (oauthError) {
      setStatus("error");
      setErrorMessage(mapGoogleOAuthError(oauthError));
      return;
    }

    const code = searchParams.get("code");
    const state = searchParams.get("state");
    if (!code || !state) {
      setStatus("error");
      setErrorMessage(
        "Missing Google authentication callback parameters. Please try signing in again."
      );
      return;
    }

    let cancelled = false;
    async function completeCallback() {
      try {
        const session = await authApi.completeGoogleAuth({
          code: code!,
          state: state!,
        });
        if (cancelled) return;

        if (!session.access_token || !session.user || typeof session.expires_in !== "number") {
          throw new Error("Incomplete session returned after Google authentication.");
        }

        setSession(session.access_token, session.expires_in, session.user);
        router.replace(getSafeRedirectPath(session.return_to));
      } catch (err) {
        if (cancelled) return;
        if (err instanceof AuthApiError && err.code === "ACCOUNT_LINK_REQUIRED") {
          setLinkEmail(err.email || "");
          setErrorMessage("");
          setStatus("link_required");
          return;
        }
        setStatus("error");
        setErrorMessage(safeGoogleCallbackError(err));
      }
    }

    completeCallback();
    return () => {
      cancelled = true;
    };
  }, [searchParams, router, setSession]);

  const handleLinkSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (isLinking) return;

    if (!linkPassword) {
      setErrorMessage("Enter your existing password to link your Google account.");
      return;
    }

    setErrorMessage("");
    setIsLinking(true);
    try {
      const session = await authApi.linkGoogleAccount({ password: linkPassword });
      if (!session.access_token || !session.user || typeof session.expires_in !== "number") {
        throw new Error("Incomplete session returned after account linking.");
      }

      setSession(session.access_token, session.expires_in, session.user);
      router.replace(getSafeRedirectPath(session.return_to));
    } catch (err) {
      setErrorMessage(safeAccountLinkError(err));
      setIsLinking(false);
    }
  };

  return (
    <main className="auth-page">
      <div className="auth-ambient auth-ambient-one" aria-hidden="true" />
      <div className="auth-ambient auth-ambient-two" aria-hidden="true" />
      <div className="auth-halo" aria-hidden="true" />
      <header className="auth-nav">
        <Link className="auth-back" href="/login">
          <ArrowLeft size={15} />
          <span>Back to Sign In</span>
        </Link>
      </header>

      <section className="auth-stage" aria-label="Google authentication callback">
        <div className="auth-card">
          <div className="auth-card-art" aria-hidden="true">
            <div className="auth-card-dots" />
          </div>
          <div className="auth-card-content">
            <div className="auth-brand">
              <span>AXIOM</span>
            </div>

            {status === "loading" && (
              <>
                <h1>Completing Google Sign-In</h1>
                <p className="auth-subtitle">
                  Verifying your Google identity and preparing your personal workspace...
                </p>
                <div className="py-8 flex justify-center" role="status" aria-live="polite">
                  <Spinner size="lg" className="text-indigo-400" />
                </div>
              </>
            )}

            {status === "error" && (
              <>
                <h1>Google Sign-In Unsuccessful</h1>
                <p className="auth-subtitle">
                  We could not complete your authentication request.
                </p>
                <div className="auth-form">
                  <div className="auth-error" role="alert">
                    {errorMessage}
                  </div>
                  <Link href="/login" className="auth-submit">
                    Return to Sign In <ArrowRight size={15} />
                  </Link>
                </div>
              </>
            )}

            {status === "link_required" && (
              <>
                <h1>Confirm your AXIOM account</h1>
                <p className="auth-subtitle">
                  An account already exists for{" "}
                  <strong className="text-slate-100">{linkEmail || "this email"}</strong>. Enter
                  your existing password to securely link Google Sign-In.
                </p>
                <form className="auth-form" onSubmit={handleLinkSubmit} noValidate>
                  <div className="auth-password-control">
                    <label className="auth-label" htmlFor="link-password">
                      Existing AXIOM Password
                    </label>
                    <div className="auth-field auth-password-field">
                      <Lock className="auth-field-icon" aria-hidden="true" />
                      <input
                        id="link-password"
                        name="password"
                        type="password"
                        autoComplete="current-password"
                        placeholder="Enter your existing password"
                        value={linkPassword}
                        onChange={(e) => {
                          setLinkPassword(e.target.value);
                          setErrorMessage("");
                        }}
                        required
                      />
                    </div>
                  </div>

                  {errorMessage && (
                    <div className="auth-error" role="alert">
                      {errorMessage}
                    </div>
                  )}

                  <button className="auth-submit" type="submit" disabled={isLinking}>
                    {isLinking ? (
                      <span className="auth-spinner" aria-label="Linking account" />
                    ) : (
                      <>
                        Confirm &amp; Link Google Account <ArrowRight size={15} />
                      </>
                    )}
                  </button>
                </form>
              </>
            )}
          </div>
        </div>
      </section>
    </main>
  );
}
