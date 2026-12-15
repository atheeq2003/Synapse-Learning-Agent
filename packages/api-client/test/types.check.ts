// Compile-time checks only (run by `npm run typecheck`): the client is typed from the schema.
import { createApiClient, type Problem } from "../src/index";

type Equal<A, B> = (<T>() => T extends A ? 1 : 2) extends <T>() => T extends B ? 1 : 2 ? true : false;
const expectTrue = <T extends true>(): T | undefined => undefined;

const client = createApiClient("http://localhost:8000");

export async function instanceIsTyped(): Promise<void> {
  const { data, error } = await client.GET("/v1/instance");
  if (data) {
    const email: boolean = data.flags.email;
    const mode: "hosted" | "self_host" = data.mode;
    void email;
    void mode;
    expectTrue<Equal<keyof typeof data.flags, FlagName>>();
  }
  if (error) {
    expectTrue<Equal<typeof error, Problem>>();
  }
  // @ts-expect-error unknown paths do not type-check
  await client.GET("/v1/nope");
}

type FlagName =
  | "budgets"
  | "agents"
  | "demo"
  | "byo_keys"
  | "email"
  | "require_email_confirmation"
  | "reminders"
  | "push"
  | "billing";
