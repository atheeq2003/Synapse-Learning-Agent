import type { Metadata } from "next";
import { Suspense } from "react";

import { ResetPasswordScreen } from "./reset-password-screen";

export const metadata: Metadata = { title: "Reset your password" };

export default function ResetPasswordPage() {
  return (
    <Suspense>
      <ResetPasswordScreen />
    </Suspense>
  );
}
