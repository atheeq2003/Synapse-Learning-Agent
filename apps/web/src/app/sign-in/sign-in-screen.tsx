"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";

import { AuthCard, Notice } from "@/components/auth-card";
import { CredentialsForm } from "@/components/credentials-form";
import { OAuthButtons } from "@/components/oauth-buttons";
import { useInstance } from "@/hooks/use-instance";
import { api, SIGNED_OUT_REASON } from "@/lib/api";
import { OAUTH_IN_USE_MESSAGE, SIGNED_OUT_MESSAGE } from "@/lib/messages";

export function SignInScreen() {
  const router = useRouter();
  const params = useSearchParams();
  const instance = useInstance();

  const note =
    params.get("reason") === SIGNED_OUT_REASON
      ? SIGNED_OUT_MESSAGE
      : params.get("error") === "oauth_email_in_use"
        ? OAUTH_IN_USE_MESSAGE
        : params.get("created")
          ? "Account created. Sign in."
          : params.get("confirmed")
            ? "Email confirmed. Sign in."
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
        New here?{" "}
        <Link href="/sign-up" className="text-primary underline-offset-4 hover:underline">
          Create an account
        </Link>
      </p>
    </AuthCard>
  );
}
