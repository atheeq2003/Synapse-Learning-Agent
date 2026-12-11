import type { Metadata } from "next";
import { Suspense } from "react";

import { UnsubscribeScreen } from "./unsubscribe-screen";

export const metadata: Metadata = { title: "Reminders off" };

export default function UnsubscribePage() {
  return (
    <Suspense>
      <UnsubscribeScreen />
    </Suspense>
  );
}
