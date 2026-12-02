"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";

import { AuthCard, Notice } from "@/components/auth-card";
import { CredentialsForm } from "@/components/credentials-form";
import { OAuthButtons } from "@/components/oauth-buttons";
import { useInstance } from "@/hooks/use-instance";
import { api, SIGNED_OUT_REASON } from "@/lib/api";
import { oauthRefusalText, SIGNED_OUT_MESSAGE } from "@/lib/messages";

export function SignInScreen() {
  const router = useRouter();
  const params = useSearchParams();
  const instance = useInstance();

  const refusal = oauthRefusalText(params.get("error"));
  const note =
    params.get("reason") === SIGNED_OUT_REASON
      ? SIGNED_OUT_MESSAGE
      : refusal
        ? refusal
        : params.get("created")
          ? "Account created. Sign in."
          : params.get("confirmed")
            ? "Email confirmed. Sign in."
            : params.get("reset")
              ? "Password changed. Sign in with the new one."
              : null;

  return (
    <AuthCard title="Sign in">
      {note ? <Notice>{note}</Notice> : null}
      <OAuthButtons providers={instance?.oauth_providers ?? []} />
      <CredentialsForm
        mode="sign-in"
        submitLabel="Sign in"
        onSubmit={(email, password) => api().signIn(email, password)}
        onDone={() => router.replace("/")}
      />
      <p className="text-sm text-muted-foreground">
        <Link href="/reset-password" className="text-primary underline-offset-4 hover:underline">
          Forgot your password?
        </Link>
      </p>
      <p className="text-sm text-muted-foreground">
        New here?{" "}
        <Link href="/sign-up" className="text-primary underline-offset-4 hover:underline">
          Create an account
        </Link>
      </p>
    </AuthCard>
  );
}
