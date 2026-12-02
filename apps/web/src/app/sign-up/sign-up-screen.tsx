"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";

import { AuthCard } from "@/components/auth-card";
import { CredentialsForm } from "@/components/credentials-form";
import { OAuthButtons } from "@/components/oauth-buttons";
import { useInstance } from "@/hooks/use-instance";
import { api } from "@/lib/api";
import { PENDING_EMAIL_KEY } from "@/lib/pending-email";

export function SignUpScreen() {
  const router = useRouter();
  const instance = useInstance();

  async function done(email: string) {
    // The confirm step only shows when this instance asks for a confirmed address. If the
    // instance has not answered yet, ask once more; if that fails too, assume it does.
    let needsConfirmation = instance?.flags.require_email_confirmation;
    if (!instance) {
      const result = await api().instance();
      needsConfirmation = result.ok ? result.data.flags.require_email_confirmation : true;
    }
    if (needsConfirmation) {
      try {
        sessionStorage.setItem(PENDING_EMAIL_KEY, email);
      } catch {
        // The confirm screen then asks for the address.
      }
      router.replace("/confirm");
    } else {
      router.replace("/sign-in?created=1");
    }
  }

  return (
    <AuthCard title="Create your account">
      <OAuthButtons providers={instance?.oauth_providers ?? []} />
      <CredentialsForm
        mode="sign-up"
        submitLabel="Create account"
        onSubmit={(email, password) => api().signUp(email, password)}
        onDone={(email) => void done(email)}
      />
      <p className="text-sm text-muted-foreground">
        Have an account?{" "}
        <Link href="/sign-in" className="text-primary underline-offset-4 hover:underline">
          Sign in
        </Link>
      </p>
    </AuthCard>
  );
}
