import * as Sentry from "@sentry/nextjs";

import { sentryOptions } from "@/lib/sentry";

Sentry.init({
  ...sentryOptions(),
  // No session replay, no console or UI breadcrumbs: they can hold what a person typed.
  integrations: (defaults) =>
    defaults.filter((integration) => integration.name !== "Breadcrumbs"),
});

export const onRouterTransitionStart = Sentry.captureRouterTransitionStart;
