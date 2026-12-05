import type { Metadata } from "next";

import { DeleteAccountScreen } from "./delete-account-screen";

export const metadata: Metadata = { title: "Delete account" };

export default function DeleteAccountPage() {
  return <DeleteAccountScreen />;
}
