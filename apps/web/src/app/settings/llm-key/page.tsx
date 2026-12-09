import type { Metadata } from "next";

import { LlmKeyScreen } from "./llm-key-screen";

export const metadata: Metadata = { title: "LLM key" };

export default function LlmKeyPage() {
  return <LlmKeyScreen />;
}
