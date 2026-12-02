import type { Metadata } from "next";
import { Suspense } from "react";

import { ConfirmScreen } from "./confirm-screen";

export const metadata: Metadata = { title: "Confirm your email" };

export default function ConfirmPage() {
  return (
    <Suspense>
      <ConfirmScreen />
    </Suspense>
  );
}
