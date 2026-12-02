"use client";

import Link from "next/link";

import { SignedInPage } from "@/components/signed-in-page";

/** `/settings`: the list of settings pages. */
export function SettingsScreen() {
  return (
    <SignedInPage>
      <h1 className="font-display text-display">Settings</h1>
      <ul className="mt-6 space-y-2">
        <li>
          <Link href="/settings/sessions" className="text-primary underline-offset-4 hover:underline">
            Sessions
          </Link>
        </li>
      </ul>
    </SignedInPage>
  );
}
